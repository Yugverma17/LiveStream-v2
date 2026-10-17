"""Pulse-and-confirm auto-follow controller.

The video this sees is ~0.5-1 s old, so a continuous "speed proportional to error"
controller keeps adding corrections it can't see yet. It flew the camera off a still
object on 2026-07-27. So every movement is a bounded PULSE (fixed speed and duration),
followed by a HOLD until the video proves the pulse landed (the box moves by more than
`confirm_move`) or a timeout expires. At most one unseen correction is ever in flight.

Pure logic: no I/O, no GPU. Ported unchanged from the original detection.py main loop.
"""

import logging

from .geometry import clamp, err_to_angle, fov_at_zoom, slider_to_gain

log = logging.getLogger("follow")


class PulseController:
    def __init__(self, params, optics):
        self.p = params
        self.optics = optics
        self.loop_delay = params.loop_delay_init   # survives target changes, like the original
        self.reset()

    def reset(self):
        """A new target was selected: forget everything about the previous one."""
        self.pulse_until = 0.0
        self.pulse_pan = 0.0
        self.pulse_tilt = 0.0
        self.awaiting_confirm = False
        self.confirm_ref = None          # (cx, cy) when the current pulse began
        self.confirm_deadline = 0.0
        self.settle_until = 0.0
        self.pulse_end_ts = 0.0
        # alpha-beta estimate of the target's angle and angular speed
        self.ang_x = self.ang_y = None
        self.vel_x = self.vel_y = 0.0
        self.ang_ts = 0.0

    # ------------------------------------------------------------------------------
    def step(self, now, cx, cy, zoom, slider, reacquired_now=False, yaw=0.0):
        """One frame with the target visible at (cx, cy) as fractions of the frame.

        Returns (pan, tilt) speeds to command this frame; (0, 0) means hold still.
        """
        p = self.p
        ex, ey = cx - 0.5, cy - 0.5

        hfov = fov_at_zoom(self.optics.hfov_1x, zoom)
        vfov = fov_at_zoom(self.optics.vfov_1x, zoom)
        ang_x = err_to_angle(ex, hfov)
        ang_y = err_to_angle(ey, vfov)
        self._update_velocity(now, ang_x, ang_y, reacquired_now)

        if now < self.pulse_until:
            return self.pulse_pan, self.pulse_tilt            # mid-pulse: keep the same speed

        if self.awaiting_confirm:
            self._check_confirm(now, cx, cy, ex, ey, reacquired_now, yaw)
            return 0.0, 0.0                                   # hold still until proven

        if not p.use_predictive:
            return self._legacy_pulse(now, cx, cy, ex, ey, zoom, slider, ang_x, ang_y, yaw)
        return self._predictive_pulse(now, cx, cy, ang_x, ang_y, hfov, vfov, zoom, slider)

    # ------------------------------------------------------------------------------
    def _update_velocity(self, now, ang_x, ang_y, reacquired_now):
        """Alpha-beta filter. Only trusted while the camera is still: during a pulse the
        apparent motion is mostly our own, which would corrupt the estimate."""
        p = self.p
        camera_moving = now < self.pulse_until or now < self.settle_until
        if self.ang_x is None or camera_moving or reacquired_now:
            self.ang_x, self.ang_y, self.ang_ts = ang_x, ang_y, now   # re-baseline, keep velocity
            return
        dt = now - self.ang_ts
        if dt <= 0.02:
            return
        pred_x = self.ang_x + self.vel_x * dt
        pred_y = self.ang_y + self.vel_y * dt
        res_x, res_y = ang_x - pred_x, ang_y - pred_y
        self.ang_x = pred_x + p.vel_alpha * res_x
        self.ang_y = pred_y + p.vel_alpha * res_y
        self.vel_x = clamp(self.vel_x + p.vel_beta * res_x / dt, -p.vel_max, p.vel_max)
        self.vel_y = clamp(self.vel_y + p.vel_beta * res_y / dt, -p.vel_max, p.vel_max)
        self.ang_ts = now

    def _check_confirm(self, now, cx, cy, ex, ey, reacquired_now, yaw):
        p = self.p
        if reacquired_now:
            # The anchor jumped to a (possibly different) box: that discontinuity is not our
            # camera move landing, so re-baseline and keep waiting for a real move.
            self.confirm_ref = (cx, cy)
        moved = (self.confirm_ref is not None and
                 (abs(cx - self.confirm_ref[0]) > p.confirm_move or
                  abs(cy - self.confirm_ref[1]) > p.confirm_move))
        if now < self.settle_until:
            return
        if moved:
            self.awaiting_confirm = False
            measured = now - self.pulse_end_ts
            if p.loop_delay_min <= measured <= p.loop_delay_max:
                self.loop_delay = (1.0 - p.loop_delay_ema) * self.loop_delay + p.loop_delay_ema * measured
            log.info("[FOLLOW] confirmed dcx=%+.3f dcy=%+.3f -> new ex=%+.3f ey=%+.3f "
                     "| delay meas=%.2fs ema=%.2fs yaw=%+.1f",
                     cx - self.confirm_ref[0], cy - self.confirm_ref[1], ex, ey,
                     measured, self.loop_delay, yaw)
        elif now >= self.confirm_deadline:
            self.awaiting_confirm = False
            log.info("[FOLLOW] confirm TIMEOUT (video never showed the last nudge; ex still %+.3f, "
                     "yaw=%+.1f) - pipeline likely too slow/stale", ex, yaw)

    def _start_pulse(self, now, cx, cy, pan, tilt, dur):
        self.pulse_pan, self.pulse_tilt = pan, tilt
        self.pulse_until = now + dur
        self.pulse_end_ts = now + dur            # for the loop-delay measurement
        self.settle_until = now + dur + self.p.settle_min
        self.confirm_deadline = now + dur + self.p.confirm_timeout
        self.confirm_ref = (cx, cy)              # where it was BEFORE this nudge
        self.awaiting_confirm = True

    def _legacy_pulse(self, now, cx, cy, ex, ey, zoom, slider, ang_x, ang_y, yaw):
        """Fixed small magnitude, fixed duration, zoom-scaled. Reacts late, but every pulse is
        small enough that confirm-stacking cannot build into an overshoot."""
        p = self.p
        need_pan = abs(ex) > p.legacy_deadzone
        need_tilt = abs(ey) > p.legacy_deadzone
        if not (need_pan or need_tilt):
            return 0.0, 0.0
        speed = max(p.legacy_speed_min, float(slider) / zoom)
        pan = p.pan_sign * speed * (1 if ex > 0 else -1) if need_pan else 0.0
        tilt = p.tilt_sign * -speed * (1 if ey > 0 else -1) if need_tilt else 0.0
        self._start_pulse(now, cx, cy, pan, tilt, p.legacy_pulse_dur)
        log.info("[FOLLOW] pulse pan=%+.1f tilt=%+.1f zoom=%.1fx ex=%+.3f ey=%+.3f yaw=%+.1f "
                 "| diag ang=(%+.2f,%+.2f) vel=(%+.1f,%+.1f)",
                 pan, tilt, zoom, ex, ey, yaw, ang_x, ang_y, self.vel_x, self.vel_y)
        return pan, tilt

    def _predictive_pulse(self, now, cx, cy, ang_x, ang_y, hfov, vfov, zoom, slider):
        """Disabled path (see FollowParams.use_predictive). Kept for the absolute-angle fix."""
        p = self.p
        lead_x = ang_x + self.vel_x * self.loop_delay
        lead_y = ang_y + self.vel_y * self.loop_delay
        dz_x = err_to_angle(p.predictive_deadzone, hfov)
        dz_y = err_to_angle(p.predictive_deadzone, vfov)
        if not (abs(lead_x) > dz_x or abs(lead_y) > dz_y):
            return 0.0, 0.0
        gain = slider_to_gain(slider, p)
        step_x = clamp(lead_x * gain, -p.max_step_deg, p.max_step_deg)
        step_y = clamp(lead_y * gain, -p.max_step_deg, p.max_step_deg)
        mag = max(abs(step_x), abs(step_y))
        dur = clamp(mag / p.pulse_speed_ref, p.pulse_dur_min, p.pulse_dur_max)
        pan = clamp(p.pan_sign * step_x / dur, -p.pulse_speed_max, p.pulse_speed_max)
        tilt = clamp(p.tilt_sign * -step_y / dur, -p.pulse_speed_max, p.pulse_speed_max)
        if abs(pan) < p.pulse_speed_min:
            pan = 0.0
        if abs(tilt) < p.pulse_speed_min:
            tilt = 0.0
        if pan == 0.0 and tilt == 0.0:
            return 0.0, 0.0
        self._start_pulse(now, cx, cy, pan, tilt, dur)
        log.info("[FOLLOW] pulse pan=%+.1f tilt=%+.1f dur=%.2fs | zoom=%.1fx hfov=%.1f "
                 "lead=(%+.2f,%+.2f) gain=%.2f delay=%.2fs",
                 pan, tilt, dur, zoom, hfov, lead_x, lead_y, gain, self.loop_delay)
        return pan, tilt
