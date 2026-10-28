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


# Other cameras, picked from what the remote reports (model) and the portal's view switch.
# ZT6 normal camera: 84.5 deg horizontal per SIYI's listing, 16:9. ZT6 thermal: 640x512 with a
# 13 mm lens; 32.9 x 26.6 deg assumes the usual 12 um pixel pitch (SIYI does not list it).
ZT6_NORMAL = CameraOptics(hfov_1x=84.5, vfov_1x=54.1)
ZT6_THERMAL = CameraOptics(hfov_1x=32.9, vfov_1x=26.6)


def optics_for(model, image_type):
    """Optics of the MAIN picture for a camera model ("ZT6", ...) and view ("thermal", "wide",
    "split" or None). Unknown models keep the ZR10 numbers the controller was tuned with."""
    if model == "ZT6":
        return ZT6_THERMAL if image_type == "thermal" else ZT6_NORMAL
    return CameraOptics()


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

    # ── Robustness additions (2026-10, branch ai-follow-robustness; unproven in flight) ──
    # Command timing: comms pushes changes at once, the remote polls every 0.1 s, so a pulse can
    # run up to ~0.2 s longer than asked. Every pulse is sized for that worst case.
    cmd_overrun: float = 0.2
    cmd_period: float = 0.1            # shortest pulse worth sending
    # Anti-oscillation: the deadzone (as an angle) is never smaller than this share of the
    # worst-case pulse, so one pulse can't jump the target past the far edge of the deadzone.
    # Matters at high zoom, where the 6 deg/s floor x 0.2 s is a big part of the picture.
    osc_margin: float = 0.6
    deadzone_max: float = 0.40
    # Confirm by camera motion seen in the video (global shift), not by the box moving.
    confirm_shift_frac: float = 0.1    # share of the expected shift that proves the pulse landed
    # Lead for moving targets: only with a velocity measured on a motion-compensated picture.
    use_lead: bool = True
    lead_min_speed: float = 0.03       # frame widths per second before lead is used
    lead_max_step_frac: float = 0.35   # one pulse never turns more than this share of the view
    lead_max_dur: float = 0.6
    lead_speed_mult_max: float = 2.0   # lead may at most double the slider speed
    # Gaps: a target unseen this long comes back as a fresh baseline (no stale confirm).
    gap_rebaseline_s: float = 0.6
    stream_gap_s: float = 1.0          # no frames this long = the stream paused
    stale_correction_s: float = 0.5    # comms: a correction older than this is never re-sent
    stale_giveup_s: float = 15.0       # comms: video stopped this long -> give up the target

    # Target identity (locator)
    gate_min: float = 0.08             # smallest accepted jump of the followed box (frame fraction)
    gate_min_known: float = 0.04       # ... when the camera's own motion was measured
    gate_sigma: float = 3.0
    gate_size_mult: float = 1.0        # + this many box sizes
    search_growth: float = 0.25        # search radius grows this much per second lost
    search_max: float = 0.45
    size_ratio_max: float = 2.0        # re-acquired box vs last size (relaxed after zoom changes)
    zoom_settle_s: float = 2.5
    ambiguity_ratio: float = 0.5       # nearest candidate must be this much closer than the next
    reid_margin: float = 0.04          # best appearance must beat the next by this much
    reid_update_min_sim: float = 0.5   # refresh the signature only if it still looks like itself
    swap_patience: int = 3             # detections an off-track exact id must persist to be trusted
    history_s: float = 3.0             # where each id was lately (seeds a selection we can't see)
    cut_search: float = 0.25           # radius around the last position after a view switch/reconnect
    small_box_frac: float = 0.05       # box height share below which the detector also looks at a crop
    crop_frac: float = 0.33            # crop side as a share of the frame width


DEFAULT_SLIDER = 22.0                  # mid-slider until the website's value arrives
