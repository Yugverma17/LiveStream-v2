"""Keeps track of WHICH box is the followed target, even when the tracker's id changes.

ByteTrack sometimes drops an id for a frame, or gives the same object a new one (e.g. a
person sitting down), and two look-alikes crossing can swap ids. This module:
  * when the target's box touches another of the same kind (crossing, overtaking), stops
    learning its motion and coasts; when they separate, the box that continues the target's
    motion (or looks like it) is the target, whatever id the tracker gave it;
  * predicts where the target is (target_filter.py: Kalman filter on a motion-compensated
    picture) and only trusts the followed id while its box stays where the object can be.
    An id that jumps off that track is a suspected id swap: a box that is on the track takes
    over, or the jump has to persist for `swap_patience` detections before it is believed;
  * waits `reacquire_grace` frames before giving up on the exact id (a one-frame flicker
    once made follow ping-pong between two nearby objects);
  * never re-acquires an id that was in the picture TOGETHER with the target: that is someone
    else (a bystander standing where the target vanished is the classic wrong grab);
  * then searches around the PREDICTED position, in a radius that grows the longer the
    target is gone, among boxes of the same kind (car/truck/bus count as one kind) and of a
    plausible size;
  * re-locks by APPEARANCE (ReID signature, cosine >= `reid_threshold`, clearly better than
    the next candidate) when there is appearance to compare. If appearance finds nothing,
    it stays lost and lets the lost timeout give up cleanly (nearest-box once grabbed the
    wrong person);
  * falls back to position only when there is no appearance to compare (no ReID, boxes too
    small for it, or just after a view switch), and then only when ONE candidate is clearly
    the nearest. Two look-alikes equally close: it waits rather than guesses.
"""

import logging
import math

from .target_filter import TargetFilter

log = logging.getLogger("follow")

# Classes the detector confuses with each other frame to frame (COCO ids): a car seen as a
# truck is still the followed car.
KINDS = ({2, 5, 7},                       # car, bus, truck
         {1, 3},                          # bicycle, motorcycle
         set(range(15, 24)))              # cat .. giraffe (animals; thermal blurs them)


def same_kind(a, b):
    if a is None or b is None or a == b:
        return True
    return any(a in k and b in k for k in KINDS)


def _iou(a, b):
    ix = max(0, min(a.x2, b.x2) - max(a.x1, b.x1))
    iy = max(0, min(a.y2, b.y2) - max(a.y1, b.y1))
    inter = ix * iy
    if inter == 0:
        return 0.0
    union = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter
    return inter / union if union > 0 else 0.0


class TargetLocator:
    def __init__(self, params, reid, frame_w, frame_h):
        self.p = params
        self.reid = reid                 # may be None, or have .available == False
        self.w, self.h = frame_w, frame_h
        self.filter = TargetFilter()
        self._reid_failed_logged = False
        self.reset(None)

    def reset(self, tid):
        self.active_tid = tid
        self.lineage = {tid} if tid is not None else set()   # every id this target has had
        self.last_norm = None            # (cx, cy) where the target was last seen
        self.exact_miss = 0
        self.feature = None              # ReID signature of the locked target
        self.feature_frame = -10 ** 9    # a new target's signature is taken at once
        self.filter.clear()
        self.lost_since = None
        self.last_seen = None
        self.suspect = 0                 # detections the followed id has been off its track
        self.after_cut = False
        self.zoom_changed_at = None
        self.co_visible = {}             # tid -> last time it was seen alongside the locked target
        self.merged_with = set()         # ids touching the target right now (crossing)
        self.merged_since = None
        self._motion_known = False

    # ------------------------------------------------------------------ events
    def seed(self, now, cx, cy, w=None, h=None):
        """A selection we can't see (yet): start from where it was clicked or last seen."""
        self.filter.init(now, cx, cy, w, h)
        self.last_norm = (cx, cy)
        self.exact_miss = self.p.reacquire_grace          # its id is gone: search right away

    def on_cut(self, now, view_changed):
        """New picture (view switch, reconnect): ids are new, motion is unknown."""
        self.co_visible.clear()
        self.merged_with, self.merged_since = set(), None
        self.filter.forget_velocity(pos_var=(self.p.cut_search / 3) ** 2)
        self.after_cut = True
        self.exact_miss = max(self.exact_miss, self.p.reacquire_grace)
        if self.lost_since is None:
            self.lost_since = now
        if view_changed:
            self.feature = None           # a thermal look can't be compared with a colour one

    def on_gap(self, now):
        """No frames for a while: where it went meanwhile is unknown."""
        self.filter.forget_velocity(pos_var=(self.p.reacquire_dist / 2) ** 2)

    def on_zoom(self, now, ratio):
        self.filter.scale_about_centre(ratio)
        self.zoom_changed_at = now

    # ------------------------------------------------------------------ main
    @property
    def _reid_ok(self):
        return self.reid is not None and getattr(self.reid, "available", False)

    def _norm(self, box):
        cx, cy = box.center_norm(self.w, self.h)
        return cx, cy, (box.x2 - box.x1) / self.w, (box.y2 - box.y1) / self.h

    def _zoom_recent(self, now):
        return self.zoom_changed_at is not None and now - self.zoom_changed_at < self.p.zoom_settle_s

    def locate(self, frame_count, frame, boxes, cls_to_follow, now=None, shift=None,
               ego_extra=(0.0, 0.0), fresh=True):
        """Returns (box or None, reacquired_now, reacquired_tid or None).

        `shift` is the camera motion seen this frame (dx, dy) or None if unknown; `ego_extra`
        how far our own pulse may move the picture without that being measured; `fresh` is
        False when the boxes are last frame's (detection runs every 2nd frame).
        """
        if now is None:
            now = frame_count / 25.0
        if not self.filter.initialized and self.last_norm is not None:
            self.filter.init(now, *self.last_norm)
        self.filter.predict(now, shift or (0.0, 0.0), coasting=self.lost_since is not None)
        motion_known = self._motion_known = shift is not None

        exact = None
        for b in boxes:
            if b.tid == self.active_tid:
                exact = b
                break

        if exact is not None:
            return self._on_exact(exact, frame_count, frame, boxes, cls_to_follow, now, ego_extra,
                                  fresh, motion_known)

        self.exact_miss += 1
        if self.lost_since is None:
            self.lost_since = now
        if self.exact_miss < self.p.reacquire_grace or not self.filter.initialized:
            return None, False, None

        best, how = self._search(frame, boxes, cls_to_follow, now, ego_extra)
        if best is None:
            return None, False, None
        self._take(best, now, frame_count, frame, boxes, fresh, motion_known, reinit=True)
        log.info("[FOLLOW] re-acquired by %s track_id=%s", how, best.tid)
        return best, True, best.tid

    def _touching(self, box, boxes, cls):
        """Same-kind boxes overlapping `box` (each grown by 20%): a crossing in progress."""
        def grown(b):
            mx, my = 0.2 * (b.x2 - b.x1), 0.2 * (b.y2 - b.y1)
            return b.x1 - mx, b.y1 - my, b.x2 + mx, b.y2 + my
        ax1, ay1, ax2, ay2 = grown(box)
        out = []
        for o in boxes:
            if o is box or o.tid == box.tid or o.tid is None or o.tid < 0 or not same_kind(cls, o.cls):
                continue
            bx1, by1, bx2, by2 = grown(o)
            if ax1 < bx2 and bx1 < ax2 and ay1 < by2 and by1 < ay2:
                out.append(o)
        return out

    def _on_exact(self, exact, frame_count, frame, boxes, cls, now, ego_extra, fresh, motion_known):
        if not self.filter.initialized:
            self._take(exact, now, frame_count, frame, boxes, fresh, motion_known, reinit=True)
            return exact, False, None
        touching = self._touching(exact, boxes, cls)
        if touching and (self.merged_since is None or now - self.merged_since < 2.0):
            # Crossing: the tracker may swap ids now. Coast on the motion we had (no filter
            # update, no signature refresh) and follow the pair meanwhile.
            if self.merged_since is None:
                self.merged_since = now
            self.merged_with |= {b.tid for b in touching}
            cx, cy, _, _ = self._norm(exact)
            self.last_norm = (cx, cy)
            self.last_seen = now
            self.exact_miss = 0
            self.lost_since = None
            return exact, False, None
        if self.merged_with:
            group = [exact] + [b for b in boxes if b.tid in self.merged_with]
            self.merged_with, self.merged_since = set(), None
            pick = self._resolve_crossing(frame, group)
            if pick is not exact:
                self._take(pick, now, frame_count, frame, boxes, fresh, motion_known, reinit=False)
                log.info("[FOLLOW] after a crossing the target continues as track_id=%s (tracker had it as %s)",
                         pick.tid, exact.tid)
                return pick, True, pick.tid
        rx, ry = self._gate_radius(exact, now, ego_extra)
        if self.lost_since is not None:                  # back after a while: it may have moved
            r = self._search_radius(now, self.p.reacquire_dist)
            rx, ry = max(rx, r), max(ry, r)
        if self._on_track(exact, now, ego_extra, (rx, ry)):
            # back after a real gap: a fresh baseline for the filter and the controller
            gap = self.lost_since is not None and now - self.lost_since >= self.p.gap_rebaseline_s
            self._take(exact, now, frame_count, frame, boxes, fresh, motion_known, reinit=gap)
            return exact, gap, None

        # The followed id is somewhere the object can't have got to: an id swap, or a jump we
        # didn't predict. Prefer a box that IS on the track (by appearance if we can tell).
        alt, how = self._search(frame, boxes, cls, now, ego_extra, exclude=exact.tid, gate_only=True)
        if alt is not None and self._appearance_prefers(frame, alt, exact):
            self._take(alt, now, frame_count, frame, boxes, fresh, motion_known, reinit=True)
            log.info("[FOLLOW] id %s jumped off the target's track: kept the target as track_id=%s (%s)",
                     exact.tid, alt.tid, how)
            return alt, True, alt.tid
        if self._looks_like_target(frame, exact):
            self._take(exact, now, frame_count, frame, boxes, fresh, motion_known, reinit=True)
            return exact, True, None
        self.suspect += 1
        if self.suspect >= self.p.swap_patience:
            log.info("[FOLLOW] track_id=%s stayed off the predicted track for %d detections: following it there",
                     exact.tid, self.suspect)
            self._take(exact, now, frame_count, frame, boxes, fresh, motion_known, reinit=True)
            return exact, True, None
        return None, False, None

    def _take(self, box, now, frame_count, frame, boxes, fresh, motion_known, reinit):
        cx, cy, bw, bh = self._norm(box)
        if reinit or not self.filter.initialized:
            self.filter.init(now, cx, cy, bw, bh)
        elif fresh:
            self.filter.update(cx, cy, bw, bh, motion_known)
        self.active_tid = box.tid
        self.lineage.add(box.tid)
        self.last_norm = (cx, cy)
        self.exact_miss = 0
        self.suspect = 0
        self.lost_since = None
        self.after_cut = False
        self.last_seen = now
        if fresh:
            self._refresh_signature(frame_count, frame, box, boxes)
            for o in boxes:
                if o.tid is not None and o.tid >= 0 and o.tid != box.tid:
                    self.co_visible[o.tid] = now
            if len(self.co_visible) > 200:
                old = sorted(self.co_visible, key=self.co_visible.get)[:100]
                for t in old:
                    del self.co_visible[t]

    def _resolve_crossing(self, frame, group):
        """Which box of a separating group continues the target: by appearance when all can
        be compared, else by the coasted prediction (if that is clear). Unclear: keep the id."""
        exact = group[0]
        if len(group) == 1:
            return exact
        if self._reid_ok and self.feature is not None:
            feats = [(self._extract(b.crop(frame)), b) for b in group]
            if all(f is not None for f, _ in feats):
                scored = sorted(((self.reid.sim(self.feature, f), b) for f, b in feats), key=lambda t: -t[0])
                if scored[0][0] >= self.p.reid_threshold and scored[0][0] - scored[1][0] >= self.p.reid_margin:
                    return scored[0][1]
        px, py = self.filter.position
        dists = sorted(((math.hypot(self._norm(b)[0] - px, self._norm(b)[1] - py), i, b)
                        for i, b in enumerate(group)), key=lambda t: (t[0], t[1]))
        if dists[0][0] <= self.p.ambiguity_ratio * dists[1][0]:
            return dists[0][2]
        return exact

    # ------------------------------------------------------------------ geometry
    def _gate_radius(self, box, now, ego_extra):
        p = self.p
        sx, sy = self.filter.sigmas()
        _, _, bw, bh = self._norm(box)
        floor = p.gate_min_known if self._motion_known else p.gate_min
        rx = max(floor, p.gate_sigma * sx) + p.gate_size_mult * bw + ego_extra[0]
        ry = max(floor, p.gate_sigma * sy) + p.gate_size_mult * bh + ego_extra[1]
        if self._zoom_recent(now):
            rx, ry = rx + 0.2, ry + 0.2
        return rx, ry

    def _on_track(self, box, now, ego_extra, radius):
        if not self.filter.initialized:
            return True
        px, py = self.filter.position
        cx, cy, _, _ = self._norm(box)
        rx, ry = radius
        return ((cx - px) / rx) ** 2 + ((cy - py) / ry) ** 2 <= 1.0

    def _search_radius(self, now, base):
        p = self.p
        lost_for = now - self.lost_since if self.lost_since is not None else 0.0
        r = min(p.search_max, base + p.search_growth * lost_for)
        if self.after_cut:
            r = max(r, p.cut_search)
        if self._zoom_recent(now):
            r = min(p.search_max, r + 0.1)
        return r

    def _size_ok(self, box, now):
        if self.filter.w is None or self.filter.h is None:
            return True
        _, _, bw, bh = self._norm(box)
        ratio = math.sqrt(max(bw, 1e-6) * max(bh, 1e-6) / max(self.filter.w * self.filter.h, 1e-12))
        limit = self.p.size_ratio_max
        if self._zoom_recent(now) or self.after_cut:
            limit *= 2.0
        return 1.0 / limit <= ratio <= limit

    def _search(self, frame, boxes, cls, now, ego_extra, exclude=None, gate_only=False):
        """Best box for the target among the others, or (None, why)."""
        use_appearance = self._reid_ok and self.feature is not None
        px, py = self.filter.position
        cands = []
        for b in boxes:
            if b.tid is None or b.tid < 0 or b.tid == exclude or not same_kind(cls, b.cls):
                continue
            if not gate_only and b.tid in self.co_visible:
                continue                       # was seen next to the target: someone else
            if not self._size_ok(b, now):
                continue
            cx, cy, _, _ = self._norm(b)
            if gate_only:
                rx, ry = self._gate_radius(b, now, ego_extra)
            else:
                base = self.p.reid_dist if use_appearance else self.p.reacquire_dist
                rx = ry = self._search_radius(now, base)
            d = math.sqrt(((cx - px) / rx) ** 2 + ((cy - py) / ry) ** 2)
            if d <= 1.0:
                cands.append((d, b))
        if not cands:
            return None, "nothing near"

        if use_appearance:
            scored = []
            for d, b in cands:
                f = self._extract(b.crop(frame))
                if f is not None:
                    scored.append((self.reid.sim(self.feature, f), b))
            if scored:
                scored.sort(key=lambda t: -t[0])
                best_sim, best = scored[0]
                second = scored[1][0] if len(scored) > 1 else -1.0
                if best_sim >= self.p.reid_threshold and best_sim - second >= self.p.reid_margin:
                    return best, "APPEARANCE"
                return None, "appearance: no clear match"
            # every candidate is too small to compare: position decides, carefully

        cands.sort(key=lambda t: t[0])
        if len(cands) > 1 and cands[0][0] > self.p.ambiguity_ratio * cands[1][0]:
            return None, "ambiguous"
        return cands[0][1], "proximity"

    # ------------------------------------------------------------------ appearance
    def _extract(self, crop):
        """ReID signature of a crop, or None. A failing ReID model must never stop follow:
        it just means "no appearance to compare" (position rules apply)."""
        try:
            return self.reid.extract(crop)
        except Exception as e:
            if not self._reid_failed_logged:
                self._reid_failed_logged = True
                log.warning("[FOLLOW] ReID failed (%s): following without appearance", e)
            return None

    def _appearance_prefers(self, frame, alt, exact):
        """For a suspected id swap: does appearance disagree with switching to `alt`?"""
        if not (self._reid_ok and self.feature is not None):
            return True
        fa = self._extract(alt.crop(frame))
        fe = self._extract(exact.crop(frame))
        if fa is None or fe is None:
            return True
        return self.reid.sim(self.feature, fa) >= self.reid.sim(self.feature, fe)

    def _looks_like_target(self, frame, box):
        if not (self._reid_ok and self.feature is not None):
            return False
        f = self._extract(box.crop(frame))
        return f is not None and self.reid.sim(self.feature, f) >= self.p.reid_threshold

    def _refresh_signature(self, frame_count, frame, box, boxes):
        """While we hold a confident lock, keep the signature fresh (EMA) so it adapts to slow
        pose and lighting changes. Not while another box overlaps it (the crop would mix two
        objects) and not when the new look is far from the old one (likely a swap)."""
        if not self._reid_ok or frame_count - self.feature_frame < self.p.reid_update_interval:
            return
        if any(o is not box and o.tid != box.tid and _iou(o, box) > 0.05 for o in boxes):
            return
        f = self._extract(box.crop(frame))
        if f is None:
            return
        if self.feature is not None and self.reid.sim(self.feature, f) < self.p.reid_update_min_sim:
            return
        self.feature = f if self.feature is None else 0.7 * self.feature + 0.3 * f
        self.feature_frame = frame_count
