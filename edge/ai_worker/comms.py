"""All of the worker's network I/O, on one background thread, off the video loop.

Each job runs on its own timer inside its own try/except: if one endpoint fails or is
slow, the others keep running, and the video loop never waits on the network.

Jobs (interval):
  reacquire report   as needed (>= 0.3 s apart)  keep the website's highlight in sync
  follow target      0.4 s   what the website wants followed
  gimbal status      1.0 s   live zoom (needed for angles) and yaw/pitch
  follow command     0.1 s   the correction, or stop/hold/give-up
  detections         0.2 s   clickable box list for the website
  settings + reset   2.0 s   classes, confidence, model, overlay, follow speed/switch
  counts             2.0 s   per-class counts for the Data tab
  heartbeat          5.0 s   "this worker is alive" for the admin status lights

Moving settings and counts here is a deliberate change: the original did them on the
video loop with a 2 s timeout, which could stutter the AI video when the API was slow.
"""

import logging
import threading
import time

from .follow.params import FollowParams

log = logging.getLogger("comms")


class Comms:
    def __init__(self, api, state, frame_w, frame_h, params: FollowParams = None):
        self.api = api
        self.state = state
        self.w, self.h = frame_w, frame_h
        self.p = params or FollowParams()
        self.running = True
        self.started = time.time()
        self.lost_since = None
        self.reported_reacquire = None
        self._last = {}

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="comms").start()

    def stop(self):
        self.running = False

    def _due(self, job, interval, now):
        if now - self._last.get(job, 0.0) >= interval:
            self._last[job] = now
            return True
        return False

    def _guard(self, job, fn, *args):
        try:
            fn(*args)
        except Exception:
            log.exception("comms job '%s' failed (others keep running)", job)

    def _run(self):
        while self.running:
            now = time.time()
            if self._due("reacquire", 0.3, now):
                self._guard("reacquire", self._report_reacquire)
            if self._due("target", 0.4, now):
                self._guard("target", self._poll_target)
            if self._due("gimbal", 1.0, now):
                self._guard("gimbal", self._poll_gimbal)
            if self._due("follow_cmd", 0.1, now):
                self._guard("follow_cmd", self._push_follow, now)
            if self._due("detections", 0.2, now):
                self._guard("detections", self._push_detections)
            if self._due("settings", 2.0, now):
                self._guard("settings", self._poll_settings)
            if self._due("counts", 2.0, now):
                self._guard("counts", self._push_counts)
            if self._due("heartbeat", 5.0, now):
                self._guard("heartbeat", self._heartbeat)
            time.sleep(0.02)

    # ---------------------------------------------------------------- jobs
    def _report_reacquire(self):
        _, _, _, pending, _, cls = self.state.outputs()
        if pending is not None and pending != self.reported_reacquire:
            if self.api.report_reacquire(pending, cls):
                self.reported_reacquire = pending

    def _poll_target(self):
        t = self.api.get_follow_target()
        if t is None:
            return
        tid = t.get("track_id")
        new_tid = int(tid) if tid is not None else None
        cur_tid, _ = self.state.selection()
        if new_tid != cur_tid:
            self.lost_since = None          # fresh target: reset the lost timer
        self.state.set_selection(new_tid, t.get("class_id"))

    def _poll_gimbal(self):
        g = self.api.get_gimbal_status()
        if g:
            self.state.set_gimbal(zoom=g.get("zoom"), yaw=g.get("yaw"), pitch=g.get("pitch"))

    def _push_follow(self, now):
        _, _, corr, _, tid, _ = self.state.outputs()
        if tid is None:
            return
        if not self.state.settings().follow_enabled:
            # Hard OFF: stop now and release the target server-side, instead of re-posting
            # the last correction forever.
            self.api.set_follow_cmd(0, 0, False, tid)
            self.state.clear_selection_if(tid)
            self.lost_since = None
            return
        if corr.get("found"):
            self.lost_since = None
            self.api.set_follow_cmd(corr["pan"], corr["tilt"], True, tid)
            return
        if self.lost_since is None:
            self.lost_since = now
        if now - self.lost_since > self.p.lost_timeout:
            self.api.set_follow_cmd(0, 0, False, tid)     # give up; server clears the target
            self.state.clear_selection_if(tid)
            self.lost_since = None
            log.info("Follow: target %s lost - stopping.", tid)
        else:
            self.api.set_follow_cmd(0, 0, True, tid)      # hold position, wait for re-acquire

    def _push_detections(self):
        boxes, *_ = self.state.outputs()
        self.api.push_detections(boxes, self.w, self.h)

    def _poll_settings(self):
        cfg = self.api.get_config()
        if cfg is None:
            return                                         # keep the last good settings
        cur = self.state.settings()
        classes = cfg.get("classes", {}) or {}
        self.state.set_settings(
            class_ids=tuple(int(k) for k in classes.keys()),
            conf=float(cfg.get("conf", cur.conf)),
            model=cfg.get("model", cur.model),
            overlay=bool(cfg.get("overlay", True)),
            follow_speed=float(cfg.get("follow_speed", cur.follow_speed)),
            follow_enabled=bool(cfg.get("follow_enabled", True)),
        )
        if self.api.take_reset_flag():
            self.state.request_reset()
            log.info("Counts reset from website")

    def _push_counts(self):
        _, counts, *_ = self.state.outputs()
        self.api.set_counts(counts)

    def _heartbeat(self):
        zoom, yaw, _ = self.state.gimbal()
        self.api.heartbeat({"uptime_s": round(time.time() - self.started), "zoom": zoom})
