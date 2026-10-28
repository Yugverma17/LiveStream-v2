"""The remote's control loop: every 0.1 s, fetch commands and drive the gimbal.

Safety rules, unchanged from the original gimbal_control.py:
  * manual pan/tilt (D-pad or drag) always wins over auto-follow;
  * a follow command is only used if it's active and less than 1 s old;
  * a manual command older than 1 s is treated as zero;
  * if the API can't be reached, a moving gimbal is told to stop;
  * zoom is sent only when it changes: the firmware treats a repeated "stop zooming" as
    "reset zoom", which used to undo the zoom slider within a second;
  * the angle/zoom readout runs once a second, because each query can block for 0.3 s
    and doing it faster made the D-pad feel laggy.
"""

import logging
import time

from .link import CLEAR

log = logging.getLogger("bridge")

POLL_INTERVAL = 0.1
STALE_TIMEOUT = 1.0
READOUT_INTERVAL = 1.0
SCENE_TEMP_EVERY = 2                    # thermal cameras: hottest/coldest every 2nd readout (2 s)


class Bridge:
    def __init__(self, gimbal, link):
        self.gimbal = gimbal
        self.link = link
        self.last_pan = self.last_tilt = self.last_zoom = 0
        self.last_readout = 0.0
        self.readouts = 0
        self.speed_since = None             # diagnostics: how long each speed really ran
        self.speed_val = (0, 0)

    def step(self, now):
        api = self.link.current(now)
        cmd = api.poll_cmd() if api else None
        self.link.report(cmd is not None, now)
        if cmd is None:
            self._failsafe_stop(now)
        else:
            self._one_shots(cmd, api)
            self._drive(cmd, now)
        if api and now - self.last_readout >= READOUT_INTERVAL:
            self.last_readout = now
            self._readout(api)

    # ------------------------------------------------------------------------------
    def _one_shots(self, cmd, api):
        if hasattr(self.gimbal, "choose_model"):
            self.gimbal.choose_model(cmd.get("camera_model"))   # picked in the portal for this drone
        if cmd.get("center"):
            self.gimbal.send_center()
        focus = cmd.get("focus")
        if focus:
            self.gimbal.send_focus(focus.get("touch_x", 0), focus.get("touch_y", 0))
        if cmd.get("zoom_target") is not None:
            self.gimbal.send_absolute_zoom(cmd["zoom_target"])
        att = cmd.get("attitude_target")
        if att:
            self.gimbal.send_set_attitude(att.get("yaw", 0), att.get("pitch", 0))
        measure = cmd.get("measure_temp")
        if measure:                       # the portal asked for the temperature at a point
            # Main view shows the normal camera: a temperature there would be of a point the
            # pilot isn't looking at, so none is read (the portal doesn't ask either)
            no_thermal = getattr(self.gimbal, "view", None) == "wide"
            r = None if no_thermal else self.gimbal.measure_point(measure.get("x", 0.5), measure.get("y", 0.5))
            api.report_temperature(dict(r or {}, ok=bool(r), nx=measure.get("x"), ny=measure.get("y"),
                                        request_id=measure.get("request_id")))
        if cmd.get("image_type"):
            self.gimbal.set_image_type(cmd["image_type"])
        req = cmd.get("save_preset_request")
        if req:
            # save the gimbal's TRUE angle, not the last command (it may not have got there)
            real = self.gimbal.query_attitude()
            if real:
                api.report_preset_saved(req.get("preset_id"), req.get("name", "Preset"), real["yaw"], real["pitch"])
                log.info("Saved preset '%s' at yaw=%s pitch=%s", req.get("name"), real["yaw"], real["pitch"])

    def _drive(self, cmd, now):
        pan, tilt, zoom = cmd.get("pan", 0), cmd.get("tilt", 0), cmd.get("zoom", 0)
        # How old a command is, on the SERVER's clock: "ts" is stamped by the server, and an MK15
        # whose own clock was off by over a second dropped every command as stale (Drone 1's new
        # MK15: connected, camera answering, nothing moved). Older servers don't send "now".
        server_now = cmd.get("now")
        ref = server_now if isinstance(server_now, (int, float)) else now
        ts = cmd.get("ts", 0)
        if ts and ref - ts > STALE_TIMEOUT:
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
        if zoom != self.last_zoom:
            self.gimbal.send_zoom(zoom)
        self._diagnostics(out_pan, out_tilt, manual, now)
        self.last_pan, self.last_tilt, self.last_zoom = out_pan, out_tilt, zoom

    def _failsafe_stop(self, now):
        """No commands (API unreachable, or no server): stop if we were moving."""
        if self.last_pan or self.last_tilt or self.last_zoom:
            self.gimbal.stop()
            self.last_pan = self.last_tilt = self.last_zoom = 0
            if self.speed_since is not None:
                log.info("[GIMBAL] speed STOP (API unreachable) after %.3fs", now - self.speed_since)
                self.speed_since = None

    def _readout(self, api):
        att = self.gimbal.query_attitude()
        # read_zoom: guarded against a camera's impossible readings (ZT6); query_zoom: plain
        zoom = self.gimbal.read_zoom() if hasattr(self.gimbal, "read_zoom") else self.gimbal.query_zoom()
        model = self.gimbal.query_model()               # asked once, then remembered
        extra = {}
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
        if att or zoom is not None:
            api.report_status(yaw=att["yaw"] if att else None, pitch=att["pitch"] if att else None, zoom=zoom,
                              **extra)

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

    def run(self, should_stop, clock=time.time, sleep=time.sleep):
        """Loop until should_stop() is true, then stop the gimbal safely."""
        try:
            while not should_stop():
                try:
                    self.step(clock())
                except Exception:
                    log.exception("cycle failed - stopping the gimbal and carrying on")
                    self._failsafe_stop(clock())
                sleep(POLL_INTERVAL)
        finally:
            self.gimbal.stop()
