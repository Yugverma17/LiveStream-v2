"""The remote's control loop, in three parts that never wait on each other:

  poller  (own thread)   asks the server for commands with a long-poll (GET /get_gimbal_cmd
                         ?wait=0.8): the server answers as soon as something changes, so a
                         press in the portal reaches the remote in one network trip; it asks
                         again at once after each answer. Older servers answer at once: then it
                         asks every 0.1 s, as before;
  control (the caller)   every 0.1 s, and at once when a command arrives: speed to the gimbal,
                         zoom when it changes, stop when commands go stale. It only SENDS (its
                         own UDP socket, see gimbal.py) and never waits for the camera;
  camera  (own thread)   everything that waits for a camera reply: the readout (angle, zoom,
                         model, thermal scene), focus, temperature at a point, view switch,
                         preset saves. A slow or silent camera (0.3-2.4 s per query) used to
                         hold up the D-pad: quick taps arrived as 0.14 s moves.

Safety rules, unchanged from the original gimbal_control.py:
  * manual pan/tilt (D-pad or drag) always wins over auto-follow;
  * a follow command is only used if it's active and less than 1 s old;
  * a manual command older than 1 s is treated as zero (judged on the SERVER's clock, kept
    running between answers, so a command still goes stale while a poll is open);
  * if the API can't be reached, a moving gimbal is told to stop;
  * zoom is sent only when it changes: the firmware treats a repeated "stop zooming" as
    "reset zoom", which used to undo the zoom slider within a second;
  * each one-shot (centre, focus, ...) fires exactly once (the server pops it on read).

End stops: a side the gimbal is pushed towards but doesn't turn any further is reported in
the readout ("at_limit", see limits.py), and the portal draws a red edge there. While the
gimbal is pushed, its angle is read every 0.2 s (angle only) to notice that sooner.

Measuring: while the portal's measuring switch wants the drone's own height ("telemetry" in
the server's answer), the drone's telemetry is read (telemetry.py) and its height goes out
with the readout. Otherwise nothing is opened or sent on the drone's link.

Control delay: the remote tells the server, on its next poll, when (server clock) it applied
the latest command; the portal shows the delay, and the log gets median/p90 every 30 s.

step(now) runs one cycle of all three in the caller's thread (tests, and the old behaviour).
"""

import logging
import queue
import threading
import time

from .limits import LimitWatch
from .link import CLEAR

log = logging.getLogger("bridge")

POLL_INTERVAL = 0.1                     # control cycle; poll pace for servers without long-poll
LONG_POLL_S = 0.8                       # how long the server may hold a poll open
STALE_TIMEOUT = 1.0
READOUT_INTERVAL = 1.0
QUICK_INTERVAL = 0.2                    # angle only, while the gimbal is pushed (end stops)
SCENE_TEMP_EVERY = 2                    # thermal cameras: hottest/coldest every 2nd readout (2 s)
DELAY_LOG_EVERY_S = 30.0
STOP_JOIN_S = 3.0                       # longest wait for a thread when stopping


class CameraWorker:
    """Runs what waits for the camera on its own thread: queued jobs first, in order, and
    the readout once every READOUT_INTERVAL. An error in one job never stops the others."""

    def __init__(self, readout, interval=READOUT_INTERVAL, clock=time.time):
        self.readout, self.interval, self.clock = readout, interval, clock
        self.jobs = queue.Queue()
        self._stop = threading.Event()
        self._thread = None

    def submit(self, job):
        self.jobs.put(job)

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="gimbal-camera", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self.jobs.put(None)
        if self._thread:
            self._thread.join(STOP_JOIN_S)

    def _loop(self):
        next_readout = self.clock()
        while not self._stop.is_set():
            try:
                job = self.jobs.get(timeout=max(0.0, min(next_readout - self.clock(), 0.5)))
            except queue.Empty:
                job = None
            if self._stop.is_set():
                return
            try:
                if job is not None:
                    job()
                elif self.clock() >= next_readout:
                    next_readout = self.clock() + self.interval
                    self.readout()
            except Exception:
                log.exception("camera job failed - carrying on")


class Bridge:
    def __init__(self, gimbal, link, clock=time.time, telemetry=None):
        self.gimbal = gimbal
        self.link = link
        self.clock = clock
        self.telemetry = telemetry          # DroneTelemetry, or None: this remote can't read it
        self.last_pan = self.last_tilt = self.last_zoom = 0
        self.last_readout = 0.0
        self.readouts = 0
        self.limits = LimitWatch()          # end stops: sides it can't turn any further
        self.reported_limits = None
        self.speed_since = None             # diagnostics: how long each speed really ran
        self.speed_val = (0, 0)
        self.api = None                     # the server's API that answered last
        # the latest answer: (command, local time it arrived, server time then or None)
        self.latest = None
        self.applied = None                 # (ts, server time applied): told to the server next poll
        self.delays = []                    # ms from the server to the gimbal, for the log
        self.last_delay_log = None
        self.new_cmd = threading.Event()    # wakes the control loop when a command arrives
        self.camera = None                  # CameraWorker once start()ed; None: all in the caller
        self._stop = threading.Event()
        self._poller = None

    # ------------------------------------------------------------------ one cycle, in this thread
    def step(self, now):
        api = self.link.current(now)
        cmd = self._poll(api, 0.0)
        self.link.report(cmd is not None, now)
        self.received(cmd, api, now, now)
        self.control(now)
        if api and self.camera is None and now - self.last_readout >= READOUT_INTERVAL:
            self.last_readout = now
            self._readout(api, now)

    # ------------------------------------------------------------------ threads
    def start(self):
        """Poller and camera threads; the caller then runs control() (see run())."""
        if self.camera is None:
            if hasattr(self.gimbal, "start_receiver"):
                self.gimbal.start_receiver()    # one socket, its replies read on their own thread
            self.camera = CameraWorker(self._camera_tick, interval=QUICK_INTERVAL, clock=self.clock).start()
            self._poller = threading.Thread(target=self._poll_loop, name="gimbal-poll", daemon=True)
            self._poller.start()
        return self

    def stop_threads(self):
        self._stop.set()
        if self.camera is not None:
            self.camera.stop()
        if self._poller is not None:
            self._poller.join(STOP_JOIN_S)
        if self.telemetry is not None:
            self.telemetry.want(False)
        if hasattr(self.gimbal, "stop_receiver"):
            self.gimbal.stop_receiver()

    def wait_for_cmd(self, timeout=POLL_INTERVAL):
        """Until a new command arrives or `timeout` passes (the control loop's pace)."""
        self.new_cmd.wait(timeout)
        self.new_cmd.clear()

    def _poll_loop(self):
        while not self._stop.is_set():
            t0 = self.clock()
            api = self.link.current(t0)
            cmd = self._poll(api, LONG_POLL_S)
            t1 = self.clock()
            try:
                self.link.report(cmd is not None, t1)
                self.received(cmd, api, t0, t1)
            except Exception:
                log.exception("command handling failed - carrying on")
            # no server, no answer, or an older server that answers at once: don't hammer it
            if cmd is None or "held" not in cmd:
                self._stop.wait(POLL_INTERVAL)

    def _poll(self, api, wait):
        if api is None:
            return None
        try:
            return api.poll_cmd(wait=wait, applied=self.applied)
        except Exception:
            return None

    def run(self, should_stop, clock=time.time, sleep=None):
        """Loop until should_stop() is true, then stop the gimbal safely."""
        self.start()
        try:
            while not should_stop():
                try:
                    self.control(clock())
                except Exception:
                    log.exception("cycle failed - stopping the gimbal and carrying on")
                    self._failsafe_stop(clock())
                if sleep is None:
                    self.wait_for_cmd(POLL_INTERVAL)
                else:
                    sleep(POLL_INTERVAL)
        finally:
            self.stop_threads()
            self.gimbal.stop()

    # ------------------------------------------------------------------ a command arrived
    def received(self, cmd, api, sent_at, got_at):
        """A poll's answer (None: no answer). sent_at/got_at: local times of the request."""
        if cmd is None:
            self.latest = None
            self.new_cmd.set()              # stop at once if moving
            return
        self.api = api
        server = cmd.get("now")
        if isinstance(server, (int, float)) and not isinstance(server, bool):
            # the answer left the server at "now", then travelled to us: about half the trip
            # (the time the server held the poll open doesn't count)
            held = cmd.get("held")
            held = held if isinstance(held, (int, float)) and not isinstance(held, bool) else 0.0
            server += min(1.0, max(0.0, (got_at - sent_at) - held) / 2)
        else:
            server = None                   # older servers: judge on this remote's clock
        self.latest = (cmd, got_at, server)
        if self.telemetry is not None:
            self.telemetry.want(cmd.get("telemetry"))       # measuring wants the drone's height
        self._one_shots(cmd, api)
        self.new_cmd.set()

    def _camera_job(self, job):
        if self.camera is None:
            job()
        else:
            self.camera.submit(job)

    def _one_shots(self, cmd, api):
        # quick ones (nothing to wait for) right away
        if hasattr(self.gimbal, "choose_model"):
            self.gimbal.choose_model(cmd.get("camera_model"))   # picked in the portal for this drone
        if cmd.get("center"):
            self.gimbal.send_center()
        if cmd.get("zoom_target") is not None:
            self.gimbal.send_absolute_zoom(cmd["zoom_target"])  # its answer is read without waiting
        att = cmd.get("attitude_target")
        if att:
            self.gimbal.send_set_attitude(att.get("yaw", 0), att.get("pitch", 0))
        # the ones that wait for the camera: on the camera thread
        focus = cmd.get("focus")
        if focus:
            self._camera_job(lambda: self.gimbal.send_focus(focus.get("touch_x", 0), focus.get("touch_y", 0)))
        measure = cmd.get("measure_temp")
        if measure:                       # the portal asked for the temperature at a point
            self._camera_job(lambda: self._measure(measure, api))
        if cmd.get("image_type"):
            name = cmd["image_type"]
            self._camera_job(lambda: self.gimbal.set_image_type(name))
        req = cmd.get("save_preset_request")
        if req:
            self._camera_job(lambda: self._save_preset(req, api))

    def _measure(self, measure, api):
        # Main view shows the normal camera: a temperature there would be of a point the
        # pilot isn't looking at, so none is read (the portal doesn't ask either)
        no_thermal = getattr(self.gimbal, "view", None) == "wide"
        r = None if no_thermal else self.gimbal.measure_point(measure.get("x", 0.5), measure.get("y", 0.5))
        api.report_temperature(dict(r or {}, ok=bool(r), nx=measure.get("x"), ny=measure.get("y"),
                                    request_id=measure.get("request_id")))

    def _save_preset(self, req, api):
        # save the gimbal's TRUE angle, not the last command (it may not have got there)
        real = self.gimbal.query_attitude()
        if real:
            api.report_preset_saved(req.get("preset_id"), req.get("name", "Preset"), real["yaw"], real["pitch"])
            log.info("Saved preset '%s' at yaw=%s pitch=%s", req.get("name"), real["yaw"], real["pitch"])

    # ------------------------------------------------------------------ control: never waits
    def control(self, now):
        if hasattr(self.gimbal, "poll_replies"):
            self.gimbal.poll_replies()      # zoom answers, read without waiting
        latest = self.latest
        if latest is None:
            self._failsafe_stop(now)
        else:
            cmd, got_at, server = latest
            # How old a command is, on the SERVER's clock: "ts" is stamped by the server, and an
            # MK15 whose own clock was off by over a second dropped every command as stale
            # (Drone 1's new MK15: connected, camera answering, nothing moved). The server's
            # time keeps running from the answer, so a command goes stale between answers too.
            ref = server + (now - got_at) if server is not None else now
            self._drive(cmd, ref, now, measured=server is not None)
        self._log_delays(now)

    def _drive(self, cmd, ref, now, measured=False):
        pan, tilt, zoom = cmd.get("pan", 0), cmd.get("tilt", 0), cmd.get("zoom", 0)
        ts = cmd.get("ts", 0)
        stale = bool(ts and ref - ts > STALE_TIMEOUT)
        if stale:
            pan = tilt = zoom = 0

        manual = pan != 0 or tilt != 0
        follow = cmd.get("follow")
        follow_fresh = bool(follow and follow.get("active") and follow.get("ts")
                            and ref - follow.get("ts", 0) <= STALE_TIMEOUT)
        if manual:
            out_pan, out_tilt = pan, tilt
        elif follow_fresh:
            out_pan, out_tilt = follow.get("pan", 0), follow.get("tilt", 0)
        else:
            out_pan, out_tilt = 0, 0

        self.gimbal.send_speed(out_pan, out_tilt)
        self.limits.drive(out_pan, out_tilt, now)
        if zoom != self.last_zoom:
            self.gimbal.send_zoom(zoom)
        self._diagnostics(out_pan, out_tilt, manual, now)
        self.last_pan, self.last_tilt, self.last_zoom = out_pan, out_tilt, zoom
        if measured and ts and not stale and (self.applied is None or self.applied[0] != ts):
            self.applied = (ts, ref)        # applied now, on the server's clock
            self.delays.append(max(0.0, ref - ts) * 1000)

    def _log_delays(self, now):
        if self.last_delay_log is None:
            self.last_delay_log = now
        if now - self.last_delay_log < DELAY_LOG_EVERY_S:
            return
        self.last_delay_log = now
        if self.delays:
            d = sorted(round(x) for x in self.delays)
            log.info("[DELAY] server -> gimbal: median %d ms, p90 %d ms (%d commands in %.0f s)",
                     d[len(d) // 2], d[min(len(d) - 1, int(len(d) * 0.9))], len(d), DELAY_LOG_EVERY_S)
        self.delays = []

    def _failsafe_stop(self, now):
        """No commands (API unreachable, or no server): stop if we were moving."""
        self.limits.drive(0, 0, now)
        if self.last_pan or self.last_tilt or self.last_zoom:
            self.gimbal.stop()
            self.last_pan = self.last_tilt = self.last_zoom = 0
            if self.speed_since is not None:
                log.info("[GIMBAL] speed STOP (API unreachable) after %.3fs", now - self.speed_since)
                self.speed_since = None

    # ------------------------------------------------------------------ camera thread
    def _camera_tick(self):
        """Every QUICK_INTERVAL: the full readout once a second; in between, while the gimbal
        is pushed, just the angle, reporting only a change in the end stops."""
        api = self.api
        if api is None or self.latest is None:
            return
        now = self.clock()
        if now - self.last_readout >= READOUT_INTERVAL:
            self.last_readout = now
            self._readout(api, now)
        elif self.limits.pushing():
            sides = self.limits.sample(self.gimbal.query_attitude(), now)
            if sides != self.reported_limits:
                self.reported_limits = sides
                api.report_status(at_limit=sides)

    def _readout(self, api, now=None):
        now = self.clock() if now is None else now
        att = self.gimbal.query_attitude()
        sides = self.limits.sample(att, now)
        if self.reported_limits is not None and sides != self.reported_limits:
            api.report_status(at_limit=sides)           # now: the queries below can take a while
        self.reported_limits = sides
        # read_zoom: guarded against a camera's impossible readings (ZT6); query_zoom: plain
        zoom = self.gimbal.read_zoom() if hasattr(self.gimbal, "read_zoom") else self.gimbal.query_zoom()
        model = self.gimbal.query_model()               # asked once, then remembered
        # not known (yet): say so, or the server keeps showing the camera reported before (a
        # ZT6 picked in the portal earlier kept the thermal tools up for a ZR10 on Auto)
        extra = {"model": CLEAR, "zoom_max": CLEAR, "thermal": CLEAR, "detected_model": CLEAR,
                 "scene_max": CLEAR, "scene_min": CLEAR}
        if model:
            detected = getattr(self.gimbal, "detected", None)
            view = getattr(self.gimbal, "view", None)
            extra = {"model": model[0], "zoom_max": model[1], "thermal": model[2],
                     "detected_model": detected[0] if detected else None, "view": view}
            self.readouts += 1
            if model[2] and view == "wide":
                extra.update(scene_max=CLEAR, scene_min=CLEAR)   # Main view: no temperatures shown
            elif model[2] and self.readouts % SCENE_TEMP_EVERY == 0:
                scene = self.gimbal.query_scene_temps()
                if scene:
                    extra.update(scene_max=scene["max"], scene_min=scene["min"])
        if self.telemetry is not None and self.telemetry.wanted:
            # its height, or why there is none (shown in the portal), or nothing known yet
            why = self.telemetry.problem()
            extra["drone"] = self.telemetry.latest(now) or ({"problem": why} if why else CLEAR)
        if att or zoom is not None:
            api.report_status(yaw=att["yaw"] if att else None, pitch=att["pitch"] if att else None, zoom=zoom,
                              at_limit=sides, **extra)

    def _diagnostics(self, out_pan, out_tilt, manual, now):
        """Ground truth for 'how long did it really turn', at the actuator."""
        if out_pan or out_tilt:
            if self.speed_since is None:
                self.speed_since, self.speed_val = now, (out_pan, out_tilt)
                log.info("[GIMBAL] speed START pan=%s tilt=%s source=%s", out_pan, out_tilt,
                         "MANUAL" if manual else "FOLLOW")
            elif (out_pan, out_tilt) != self.speed_val:
                log.info("[GIMBAL] speed CHANGED after %.3fs: %s -> pan=%s tilt=%s",
                         now - self.speed_since, self.speed_val, out_pan, out_tilt)
                self.speed_since, self.speed_val = now, (out_pan, out_tilt)
        elif self.speed_since is not None:
            log.info("[GIMBAL] speed STOP after %.3fs (was pan=%s tilt=%s)",
                     now - self.speed_since, *self.speed_val)
            self.speed_since = None
