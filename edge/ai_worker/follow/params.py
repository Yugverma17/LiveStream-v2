"""Every auto-follow tuning number, in one place.

Values are copied unchanged from the original detection.py (v2, July 2026). The history
behind each one is kept here because the reasons matter more than the numbers: most of
them were changed after a specific failure on real hardware.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CameraOptics:
    # SIYI ZR10: 10x optical zoom; 10-30x is digital crop (upscaled, so detection quality
    # falls off and auto-follow is most reliable at or below 10x).
    hfov_1x: float = 71.5   # horizontal field of view at 1x, per the ZR10 spec
    vfov_1x: float = 44.1   # vertical, derived for the 16:9 sensor


@dataclass(frozen=True)
class FollowParams:
    # ── Which controller runs ──
    # The angle-domain PREDICTIVE controller is disabled. Rolled back 2026-07-29 after a
    # hardware test showed two defects simulation missed:
    #  1. pulse stacking: CONFIRM_MOVE is satisfied by the target's own motion, so new
    #     pulses fired before the previous one was visible (tilt slammed -45 -> +45 -> -45);
    #  2. timing quantisation: the command path is 10 Hz, so a 0.12-0.17 s pulse can run
    #     ~0.25 s and a 5.8 deg correction lands as ~11 deg.
    # The real fix is commanding an ABSOLUTE angle (SIYI 0x0E). Only re-enable after both
    # defects are fixed and re-validated on hardware.
    use_predictive: bool = False

    # ── Legacy fixed pulse (the controller that runs) ──
    legacy_deadzone: float = 0.18      # fraction of frame from centre (~14.5 deg at 1x)
    legacy_speed_min: float = 6
    legacy_pulse_dur: float = 0.2      # e.g. 12 deg/s x 0.2 s = 2.4 deg per pulse

    # ── Confirm-before-continue (the fix for "camera marches off a still object") ──
    settle_min: float = 0.15           # hold after a pulse before trusting the video (was 0.4)
    confirm_move: float = 0.02         # normalised move that proves post-move video arrived
    confirm_timeout: float = 4.0       # safety net: re-decide anyway after this long

    # ── Direction conventions (hardware-verified) ──
    # +1 is correct: positive pan rotates the camera right. Briefly flipped on 2026-07-27
    # from a contaminated log point (a tracking jump), which drove the camera the wrong way.
    pan_sign: int = 1
    tilt_sign: int = 1

    # ── Loop delay, measured from each pulse->confirm cycle ──
    loop_delay_init: float = 0.8
    loop_delay_min: float = 0.15
    loop_delay_max: float = 2.5
    loop_delay_ema: float = 0.25       # weight of each new measurement

    # ── Target velocity estimator (alpha-beta), only trusted while the camera is still ──
    vel_alpha: float = 0.35
    vel_beta: float = 0.25
    vel_max: float = 40.0              # deg/s; beyond this it's a tracking jump

    # ── Predictive pulse sizing (disabled path) ──
    predictive_deadzone: float = 0.07
    pulse_speed_ref: float = 45.0
    pulse_speed_max: float = 60
    pulse_speed_min: float = 6
    pulse_dur_min: float = 0.12
    pulse_dur_max: float = 0.60
    max_step_deg: float = 25.0

    # Operator slider mapped onto the proven-stable gain band (predictive path only):
    # gain <= 0.55 stable everywhere tested; >= 0.70 overshoots at 3x and 5x.
    gain_min: float = 0.34
    gain_max: float = 0.55
    slider_min: float = 4.0            # must match the website slider
    slider_max: float = 40.0

    # ── Re-acquiring a lost target ──
    reacquire_grace: int = 12          # frames the exact id must be missing (was 5: caused ping-pong)
    reacquire_dist: float = 0.15       # proximity fallback radius (was 0.22)
    reid_threshold: float = 0.78       # appearance match needed (was 0.62: false matches at 0.65-0.66)
    reid_dist: float = 0.20            # appearance search radius (was 0.35)
    reid_update_interval: int = 12     # frames between refreshes of the target's signature
    lost_timeout: float = 3.5          # seconds truly missing before giving up


DEFAULT_SLIDER = 22.0                  # mid-slider until the website's value arrives
