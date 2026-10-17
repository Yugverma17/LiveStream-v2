"""Per-class object counts. Three numbers per class:

  in_frame : how many are visible right now
  total    : person -> each new track id once; other classes -> added when the class
             reappears after being absent for 30+ frames (stops a flickering parked car
             being counted repeatedly). Known limitation, kept from the original: an object
             that arrives while others of its class are visible is not added.
  unique   : appearance-deduplicated (ReID): a new track only counts if it doesn't match
             anyone already counted this session, so it survives tracker id switches.

Ported unchanged from the original detection.py. Pure logic apart from the optional
ReID object, which is injected and may be None.
"""

from . import coco

ABSENT_FRAMES_TO_RECOUNT = 30
UNIQUE_SIM_THRESHOLD = 0.65


class Counter:
    def __init__(self, reid=None, warmup_frames=60, unique_threshold=UNIQUE_SIM_THRESHOLD):
        self.reid = reid
        self.warmup = warmup_frames
        self.unique_threshold = unique_threshold
        self.totals, self.in_frame, self.was_in, self.absent = {}, {}, {}, {}
        self.seen_track_ids = {}          # person: track ids already counted in `total`
        self.unique, self.unique_features, self.unique_seen = {}, {}, {}

    def ensure_classes(self, class_ids):
        for cid in class_ids:
            if cid not in self.totals:
                self._init_class(cid)

    def _init_class(self, cid):
        self.totals[cid] = 0
        self.in_frame[cid] = 0
        self.was_in[cid] = False
        self.absent[cid] = ABSENT_FRAMES_TO_RECOUNT   # start as if absent long enough
        self.seen_track_ids[cid] = set()
        self.unique[cid] = 0
        self.unique_features[cid] = []
        self.unique_seen[cid] = set()

    def reset(self, class_ids):
        for cid in class_ids:
            self._init_class(cid)
        self.seen_track_ids.clear()

    # ---------------------------------------------------------------- per frame
    def update_unique(self, frame_count, frame, boxes, class_ids):
        """Each track id is resolved ONCE, the first time it's seen with a usable crop."""
        if self.reid is None or not getattr(self.reid, "available", False):
            return
        if frame_count <= self.warmup:
            return
        for b in boxes:
            if b.cls not in class_ids or b.tid is None or b.tid < 0:
                continue
            if b.cls not in self.unique_seen or b.tid in self.unique_seen[b.cls]:
                continue
            self.unique_seen[b.cls].add(b.tid)      # resolved regardless of the outcome
            feat = self.reid.extract(b.crop(frame))
            if feat is None:
                continue
            known = self.unique_features.get(b.cls, [])
            if all(self.reid.sim(feat, k) < self.unique_threshold for k in known):
                self.unique_features.setdefault(b.cls, []).append(feat)
                self.unique[b.cls] = self.unique.get(b.cls, 0) + 1

    def update_in_frame(self, boxes, class_ids):
        for cid in class_ids:
            self.in_frame[cid] = sum(1 for b in boxes if b.cls == cid)

    def update_totals(self, frame_count, boxes, class_ids):
        if frame_count <= self.warmup:
            return
        for cid in class_ids:
            if cid == coco.PERSON:
                seen = self.seen_track_ids.setdefault(coco.PERSON, set())
                for b in boxes:
                    if b.cls == coco.PERSON and b.tid >= 0 and b.tid not in seen:
                        seen.add(b.tid)
                        self.totals[coco.PERSON] = self.totals.get(coco.PERSON, 0) + 1
            else:
                current = self.in_frame.get(cid, 0)
                if current > 0:
                    if not self.was_in.get(cid, False) and self.absent.get(cid, 0) >= ABSENT_FRAMES_TO_RECOUNT:
                        self.totals[cid] = self.totals.get(cid, 0) + current
                    self.was_in[cid] = True
                    self.absent[cid] = 0
                else:
                    self.was_in[cid] = False
                    self.absent[cid] = self.absent.get(cid, 0) + 1

    # ---------------------------------------------------------------- reporting
    def snapshot(self, class_ids):
        """Shape the control API's /set_counts expects."""
        return {str(cid): {"label": coco.label(cid),
                           "in_frame": self.in_frame.get(cid, 0),
                           "total": self.totals.get(cid, 0),
                           "unique": self.unique.get(cid, 0)} for cid in class_ids}

    def session_counts(self, class_ids):
        return {coco.label(cid): {"in_frame": self.in_frame.get(cid, 0),
                                  "total": self.totals.get(cid, 0),
                                  "unique": self.unique.get(cid, 0)} for cid in class_ids}
