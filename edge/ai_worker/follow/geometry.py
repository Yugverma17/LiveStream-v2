"""Turning a box's position in the frame into a real angle (pinhole camera model).

Zooming narrows the view as tan(FOV_z / 2) = tan(FOV_1x / 2) / z, and an offset `e`
(fraction of the frame, -0.5..0.5) is the angle atan(2e * tan(FOV / 2)). The same pixel
offset is ~18 deg at 1x but under 4 deg at 5x, which is why angles matter.
"""

import math


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def fov_at_zoom(fov_1x_deg: float, zoom: float) -> float:
    z = max(1.0, float(zoom))
    return 2.0 * math.degrees(math.atan(math.tan(math.radians(fov_1x_deg / 2.0)) / z))


def err_to_angle(norm_err: float, fov_deg: float) -> float:
    """Fraction-from-centre (-0.5..0.5) -> degrees off the camera's axis."""
    return math.degrees(math.atan(2.0 * norm_err * math.tan(math.radians(fov_deg / 2.0))))


def angle_to_err(angle_deg: float, fov_deg: float) -> float:
    """Degrees off the camera's axis -> fraction-from-centre (inverse of err_to_angle)."""
    return math.tan(math.radians(angle_deg)) / (2.0 * math.tan(math.radians(fov_deg / 2.0)))


def slider_to_gain(slider: float, params) -> float:
    """Map the website's Follow Speed slider onto the stable gain band."""
    s = clamp(float(slider), params.slider_min, params.slider_max)
    frac = (s - params.slider_min) / (params.slider_max - params.slider_min)
    return params.gain_min + (params.gain_max - params.gain_min) * frac
