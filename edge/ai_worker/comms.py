"""All of the worker's network I/O, on one background thread, off the video loop.

Each job runs on its own timer inside its own try/except: if one endpoint fails or is
slow, the others keep running, and the video loop never waits on the network.

Jobs (interval):
  reacquire report   as needed (>= 0.3 s apart)  keep the website's highlight in sync
  follow target      0.4 s   what the website wants followed
  gimbal status      1.0 s   live zoom (needed for angles) and yaw/pitch
  follow command     0.1 s   the correction, or stop/hold/give-up (and at once when it changes)
  detections         0.2 s   clickable box list for the website
  settings + reset   2.0 s   classes, confidence, model, overlay, follow speed/switch
  counts             2.0 s   per-class counts for the Data tab
  heartbeat          5.0 s   "this worker is alive" for the admin status lights

Moving settings and counts here is a deliberate change: the original did them on the
video loop with a 2 s timeout, which could stutter the AI video when the API was slow.

The follow command is never older than the video: a correction from a frame more than
`stale_correction_s` ago (stream stalled or reconnecting, model loading) is replaced by
"hold still", and a pulse is stopped at its own end time ("until"), not when the next
frame happens to arrive. Before this, the last pulse was re-sent with a fresh time stamp for
as long as the frames stopped, and the gimbal kept turning.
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
        self.stale_since = None
        self.reported_reacquire = None
        self._last = {}
        self._pushed = None             # (ts, pan, tilt) of the last correction sent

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
            if self._due("follow_cmd", 0.1, now) or self._follow_changed(now):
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
    def _follow_changed(self, now):
        """A new pulse to start, or the running one is due to stop: don't wait for the timer."""
        _, _, corr, _, tid, _ = self.state.outputs()
        if tid is None:
            return False
        ts, pan, tilt = self._pushed or (None, 0, 0)
        if (pan or tilt) and now >= corr.get("until", float("inf")):
            return True
        return corr.get("ts") != ts and (corr.get("pan") or corr.get("tilt")) and (corr.get("pan"), corr.get("tilt")) != (pan, tilt)

    def _send_follow(self, pan, tilt, active, tid, state, ts=None):
        self._pushed = (ts, pan, tilt)
        self.api.set_follow_cmd(pan, tilt, active, tid, state)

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
            self.stale_since = None
        self.state.set_selection(new_tid, t.get("class_id"), t.get("box"))

    def _poll_gimbal(self):
        g = self.api.get_gimbal_status()
        if g:
            self.state.set_gimbal(zoom=g.get("zoom"), yaw=g.get("yaw"), pitch=g.get("pitch"))
            # which camera and which picture (ZT6 thermal vs normal): sets the follow optics
            self.state.set_view(g.get("model"), g.get("image_type"))

    def _push_follow(self, now):
        _, _, corr, _, tid, _ = self.state.outputs()
        if tid is None:
            return
        if not self.state.settings().follow_enabled:
            # Hard OFF: stop now and release the target server-side, instead of re-posting
            # the last correction forever.
            self._send_follow(0, 0, False, tid, "off")
            self.state.clear_selection_if(tid)
            self.lost_since = self.stale_since = None
            return
        if self.state.correction_age(now) > self.p.stale_correction_s:
            # No fresh frame has been through follow lately (stream stalled or reconnecting,
            # model loading): hold still, and only give up if the video stays away. A paused
            # video is not a lost target, so the lost timer doesn't run meanwhile.
            self.lost_since = None
            if self.stale_since is None:
                self.stale_since = now
            if now - self.stale_since > self.p.stale_giveup_s:
                self._send_follow(0, 0, False, tid, "lost")
                self.state.clear_selection_if(tid)
                self.stale_since = None
                log.info("Follow: no video for %.0f s - stopping (target %s).", self.p.stale_giveup_s, tid)
            else:
                self._send_follow(0, 0, True, tid, "holding")
            return
        self.stale_since = None
        if corr.get("found"):
            self.lost_since = None
            pan, tilt = corr["pan"], corr["tilt"]
            if now >= corr.get("until", float("inf")):
                pan = tilt = 0.0                          # the pulse is over, on the clock
            self._send_follow(pan, tilt, True, tid, "tracking", corr.get("ts"))
            return
        if self.lost_since is None:
            self.lost_since = now
        if now - self.lost_since > self.p.lost_timeout:
            self._send_follow(0, 0, False, tid, "lost")   # give up; server clears the target
            self.state.clear_selection_if(tid)
            self.lost_since = None
            log.info("Follow: target %s lost - stopping.", tid)
        else:
            self._send_follow(0, 0, True, tid, "searching")   # hold position, wait for re-acquire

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
