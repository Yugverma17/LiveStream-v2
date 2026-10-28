"""Pulse-and-confirm auto-follow controller.

The video this sees is ~0.5-1 s old, so a continuous "speed proportional to error"
controller keeps adding corrections it can't see yet. It flew the camera off a still
object on 2026-07-27. So every movement is a bounded PULSE (fixed speed and duration),
followed by a HOLD until the video proves the pulse landed (the box moves by more than
`confirm_move`) or a timeout expires. At most one unseen correction is ever in flight.

Pure logic: no I/O, no GPU. Ported from the original detection.py main loop, then hardened
(2026-10, not yet flown):
  * a pulse is confirmed by the SCENE shifting in the video (motion.py), which the target's
    own motion can't fake; without that, only a box move in the pulse's direction counts;
  * each pulse is sized for the command path's worst case (+0.2 s), per axis, and at high
    zoom the deadzone widens so one pulse can't throw the target past its far edge
    (ping-pong);
  * a moving target (velocity measured on the motion-compensated picture) gets a lead: the
    decision uses where it will be when the pulse lands, and the pulse may be longer. Still
    one unseen correction in flight at a time;
  * zoom changes and gaps re-baseline the confirm instead of being taken for our move.
"""

import logging
import math

from .geometry import angle_to_err, clamp, err_to_angle, fov_at_zoom, slider_to_gain

log = logging.getLogger("follow")

MAX_EGO_MISSES = 3          # frames without a motion measurement a scene confirm tolerates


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
        self.expected_shift = (0.0, 0.0)  # how far the in-flight pulse should move the scene
        self.ego_acc = [0.0, 0.0]         # scene shift seen in the video since the pulse began
        self.ego_known = False            # the shift since then was measured (bar a few frames)
        self.ego_missed = 0
        self.ego_samples = 0              # measured frames since the pulse began
        self.ego_still = 0                # frames in a row with no scene motion
        self.rebaseline = False
        self.scene_moving = False         # the last measured frame still showed camera motion
        self.shift_window_until = 0.0     # our last pulse may still be moving the picture until then
        # alpha-beta estimate of the target's angle and angular speed
        self.ang_x = self.ang_y = None
        self.vel_x = self.vel_y = 0.0
        self.ang_ts = 0.0

    # ------------------------------------------------------------------------------
    def on_zoom(self, now):
        """The zoom changed: boxes slide away from the centre, which is not our pulse landing."""
        if self.awaiting_confirm:
            self.rebaseline = True
            self.settle_until = max(self.settle_until, now + self.p.settle_min)

    def unmeasured_shift(self, now):
        """How far our own pulse may move the picture right now without that being measured
        (frame fractions), for the locator's gate."""
        if self.awaiting_confirm or now < self.shift_window_until:
            return abs(self.expected_shift[0]), abs(self.expected_shift[1])
        return 0.0, 0.0

    def step(self, now, cx, cy, zoom, slider, reacquired_now=False, yaw=0.0, shift=None, lead=None):
        """One frame with the target visible at (cx, cy) as fractions of the frame.

        `shift`: scene motion measured in the video this frame ((dx, dy), or None if unknown);
        `lead`: the target's own velocity (frames/s) when trusted, else None.
        Returns (pan, tilt) speeds to command this frame; (0, 0) means hold still.
        """
        p = self.p
        ex, ey = cx - 0.5, cy - 0.5
        self._track_ego(shift)
        if self.rebaseline:
            self.confirm_ref = (cx, cy)
            self.ego_known = False
            self.rebaseline = False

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

        if self.scene_moving:
            # the video still shows the camera turning (the end of the last pulse): deciding
            # now would size the next pulse on a position that is still changing
            return 0.0, 0.0

        if not p.use_predictive:
            return self._legacy_pulse(now, cx, cy, ex, ey, zoom, slider, ang_x, ang_y, yaw,
                                      hfov, vfov, lead)
        return self._predictive_pulse(now, cx, cy, ang_x, ang_y, hfov, vfov, zoom, slider)

    def _track_ego(self, shift):
        if shift is not None:
            self.scene_moving = abs(shift[0]) > 0.003 or abs(shift[1]) > 0.003
        else:
            self.scene_moving = False
        if not self.awaiting_confirm:
            return
        if shift is None:
            # a frame or two without a measurement only loses a little of the shift; more
            # and the total can't be trusted
            self.ego_missed += 1
            if self.ego_missed > MAX_EGO_MISSES:
                self.ego_known = False
            return
        self.ego_acc[0] += shift[0]
        self.ego_acc[1] += shift[1]
        self.ego_samples += 1
        moving = abs(shift[0]) > 0.003 or abs(shift[1]) > 0.003
        self.ego_still = 0 if moving else self.ego_still + 1

    # ------------------------------------------------------------------------------
    def _update_velocity(self, now, ang_x, ang_y, reacquired_now):
        """Alpha-beta filter. Only trusted while the camera is still: during a pulse the
        apparent motion is mostly our own, which would corrupt the estimate."""
        p = self.p
        # The video shows a pulse ~loop_delay after it was sent, so the camera counts as
        # moving until the pulse is confirmed in the video, not just until it ends.
        camera_moving = now < self.pulse_until or now < self.settle_until or self.awaiting_confirm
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
        has_shift = self.ego_known and self.ego_samples > 0
        fully_measured = has_shift and self.ego_missed == 0
        moved = False
        if has_shift:
            # The scene itself moved the way the pulse moves it, and has stopped moving: the
            # whole pulse is in the video. The target's own motion can't do this. Only a share
            # of the expected shift is required: network jitter can cut a pulse short.
            def axis(acc, exp):
                return abs(exp) > 1e-4 and acc * exp > 0 and abs(acc) >= max(0.004, p.confirm_shift_frac * abs(exp))
            ex_s, ey_s = self.expected_shift
            shifted = axis(self.ego_acc[0], ex_s) or axis(self.ego_acc[1], ey_s)
            moved = shifted and self.ego_still >= 2
            if (fully_measured and not shifted and self.ego_still >= 2 and
                    now - self.pulse_end_ts > max(2.0 * self.loop_delay, p.loop_delay_max)):
                # every frame was measured and the picture never moved: the pulse was lost on
                # the way (or too short to turn the gimbal). Decide again, don't wait 4 s.
                self.awaiting_confirm = False
                log.info("[FOLLOW] the picture never moved after the last nudge (%.1fs): deciding again",
                         now - self.pulse_end_ts)
                return
        if not moved and not fully_measured and self.confirm_ref is not None:
            # Box-only (no or partial motion measurement): the box must move the way our pulse
            # moves it (pan right -> box goes left), so a target walking away from the centre
            # can't confirm it.
            dx, dy = cx - self.confirm_ref[0], cy - self.confirm_ref[1]
            if self.pulse_pan and -math.copysign(1, self.pulse_pan) * dx > p.confirm_move:
                moved = True
            if self.pulse_tilt and math.copysign(1, self.pulse_tilt) * dy > p.confirm_move:
                moved = True
        if now < self.settle_until:
            return
        if moved:
            self.awaiting_confirm = False
            measured = now - self.pulse_end_ts
            if p.loop_delay_min <= measured <= p.loop_delay_max:
                self.loop_delay = (1.0 - p.loop_delay_ema) * self.loop_delay + p.loop_delay_ema * measured
            log.info("[FOLLOW] confirmed (%s) dcx=%+.3f dcy=%+.3f -> new ex=%+.3f ey=%+.3f "
                     "| delay meas=%.2fs ema=%.2fs yaw=%+.1f | scene shift (%+.3f,%+.3f) "
                     "expected (%+.3f,%+.3f)",
                     "scene" if fully_measured else "box",
                     cx - self.confirm_ref[0], cy - self.confirm_ref[1], ex, ey,
                     measured, self.loop_delay, yaw, self.ego_acc[0], self.ego_acc[1],
                     *self.expected_shift)
            if not fully_measured:
                # confirmed on the first sign of the move: the rest may still be arriving
                self.shift_window_until = now + 0.5
        elif now >= self.confirm_deadline:
            self.awaiting_confirm = False
            log.info("[FOLLOW] confirm TIMEOUT (video never showed the last nudge; ex still %+.3f, "
                     "yaw=%+.1f) - pipeline likely too slow/stale", ex, yaw)

    def _start_pulse(self, now, cx, cy, pan, tilt, dur, hfov, vfov):
        self.pulse_pan, self.pulse_tilt = pan, tilt
        # positive pan turns the camera right, so the scene slides left; tilt down -> scene up
        self.expected_shift = (-angle_to_err(pan * dur, hfov), angle_to_err(tilt * dur, vfov))
        self.ego_acc = [0.0, 0.0]
        self.ego_known = True
        self.ego_missed = 0
        self.ego_samples = 0
        self.ego_still = 0
        self.pulse_until = now + dur
        self.pulse_end_ts = now + dur            # for the loop-delay measurement
        self.settle_until = now + dur + self.p.settle_min
        self.confirm_deadline = now + dur + self.p.confirm_timeout
        self.confirm_ref = (cx, cy)              # where it was BEFORE this nudge
        self.awaiting_confirm = True

    def _axis_plan(self, speed, fov, dur):
        """(speed, deadzone) for one axis: a speed whose worst-case step (pulse + the command
        path's overrun) stays within the deadzone / osc_margin, the deadzone widened only if
        even the slowest pulse is too big (very high zoom)."""
        p = self.p
        max_angle = err_to_angle(min(p.legacy_deadzone / p.osc_margin, 0.49), fov)
        speed = max(p.legacy_speed_min, min(speed, max_angle / (dur + p.cmd_overrun)))
        worst = angle_to_err(speed * (dur + p.cmd_overrun), fov)
        deadzone = clamp(p.osc_margin * worst, p.legacy_deadzone, p.deadzone_max)
        return speed, deadzone

    def _legacy_pulse(self, now, cx, cy, ex, ey, zoom, slider, ang_x, ang_y, yaw, hfov, vfov,
                      lead=None):
        """Fixed small magnitude, fixed duration, zoom-scaled. Reacts late, but every pulse is
        small enough that confirm-stacking cannot build into an overshoot."""
        p = self.p
        base = max(p.legacy_speed_min, float(slider) / zoom)
        dur = p.legacy_pulse_dur
        sp_x, dz_x = self._axis_plan(base, hfov, dur)
        sp_y, dz_y = self._axis_plan(base, vfov, dur)
        if dz_x > p.legacy_deadzone or dz_y > p.legacy_deadzone:
            dur = p.cmd_period                         # very high zoom: shorter pulses first
            sp_x, dz_x = self._axis_plan(base, hfov, dur)
            sp_y, dz_y = self._axis_plan(base, vfov, dur)

        # Lead: decide on where a moving target will be when this pulse shows in the video.
        lx, ly = ex, ey
        leading = False
        if lead is not None and p.use_lead and math.hypot(*lead) >= p.lead_min_speed:
            horizon = dur + self.loop_delay + p.settle_min
            lx = clamp(ex + lead[0] * horizon, -0.5, 0.5)
            ly = clamp(ey + lead[1] * horizon, -0.5, 0.5)
            leading = True

        need_pan = abs(lx) > dz_x
        need_tilt = abs(ly) > dz_y
        if not (need_pan or need_tilt):
            return 0.0, 0.0
        if leading:
            # a longer (and at most lead_speed_mult_max x faster) pulse, never turning more than
            # lead_max_step_frac of the view, worst case included
            want_x = min(0.7 * abs(err_to_angle(lx, hfov)), p.lead_max_step_frac * hfov) if need_pan else 0.0
            want_y = min(0.7 * abs(err_to_angle(ly, vfov)), p.lead_max_step_frac * vfov) if need_tilt else 0.0
            top = base * p.lead_speed_mult_max
            sp_x = min(top, max(sp_x, want_x / (p.lead_max_dur + p.cmd_overrun)))
            sp_y = min(top, max(sp_y, want_y / (p.lead_max_dur + p.cmd_overrun)))
            dur_x = want_x / sp_x - p.cmd_overrun if need_pan else 0.0
            dur_y = want_y / sp_y - p.cmd_overrun if need_tilt else 0.0
            dur = clamp(max(dur_x, dur_y, dur), p.cmd_period, p.lead_max_dur)
        pan = p.pan_sign * sp_x * (1 if lx > 0 else -1) if need_pan else 0.0
        tilt = p.tilt_sign * -sp_y * (1 if ly > 0 else -1) if need_tilt else 0.0
        self._start_pulse(now, cx, cy, pan, tilt, dur, hfov, vfov)
        log.info("[FOLLOW] pulse pan=%+.1f tilt=%+.1f dur=%.2fs zoom=%.1fx ex=%+.3f ey=%+.3f "
                 "yaw=%+.1f | dz=(%.2f,%.2f) lead=(%+.3f,%+.3f) diag ang=(%+.2f,%+.2f) vel=(%+.1f,%+.1f)",
                 pan, tilt, dur, zoom, ex, ey, yaw, dz_x, dz_y, lx - ex, ly - ey,
                 ang_x, ang_y, self.vel_x, self.vel_y)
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
        self._start_pulse(now, cx, cy, pan, tilt, dur, hfov, vfov)
        log.info("[FOLLOW] pulse pan=%+.1f tilt=%+.1f dur=%.2fs | zoom=%.1fx hfov=%.1f "
                 "lead=(%+.2f,%+.2f) gain=%.2f delay=%.2fs",
                 pan, tilt, dur, zoom, hfov, lead_x, lead_y, gain, self.loop_delay)
        return pan, tilt
