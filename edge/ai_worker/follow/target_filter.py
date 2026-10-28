"""Where the followed object is, and where it will be: a constant-velocity Kalman filter.

One small filter per axis on the box centre (fractions of the frame), plus a smoothed size.
Camera motion measured from the picture (motion.py) is added to the prediction, so the
velocity is the OBJECT's own motion, not our pan. That is what lets the locator:
  * reject a jump of the followed id that the object can't have made (tracker id swap),
  * search where an occluded object should be now, not where it was last seen,
  * and lets the controller lead a moving object.

Pure arithmetic, no numpy: four numbers per axis.
"""

import math

Q_ACCEL = 0.02           # how much the object may accelerate, (frame/s^2)^2 per second
R_FLOOR = 0.004          # measurement noise floor (frame fraction)
R_SIZE = 0.08            # + this share of the box size (big boxes jitter more)
P0_POS, P0_VEL = 0.02 ** 2, 0.3 ** 2
COAST_DAMP_S = 1.5       # unseen: velocity fades with this time constant
TRUST_UPDATES = 6        # motion-compensated updates before the velocity is trusted


class _Axis:
    __slots__ = ("x", "v", "pxx", "pxv", "pvv")

    def __init__(self, x):
        self.x, self.v = x, 0.0
        self.pxx, self.pxv, self.pvv = P0_POS, 0.0, P0_VEL

    def predict(self, dt, shift, damp):
        self.x += self.v * dt + shift
        self.v *= damp
        q = Q_ACCEL
        self.pxx += 2 * dt * self.pxv + dt * dt * self.pvv + q * dt ** 3 / 3
        self.pxv += dt * self.pvv + q * dt * dt / 2
        self.pvv += q * dt

    def update(self, z, r):
        s = self.pxx + r
        kx, kv = self.pxx / s, self.pxv / s
        y = z - self.x
        self.x += kx * y
        self.v += kv * y
        self.pxx, self.pxv, self.pvv = ((1 - kx) * self.pxx, (1 - kx) * self.pxv,
                                        self.pvv - kv * self.pxv)

    def sigma(self):
        return math.sqrt(max(self.pxx, 0.0))


class TargetFilter:
    def __init__(self):
        self.clear()

    def clear(self):
        self._ax = self._ay = None
        self.w = self.h = None           # smoothed box size (frame fractions), None = unknown
        self.ts = None
        self.trusted = 0                 # consecutive updates with known camera motion

    @property
    def initialized(self):
        return self._ax is not None

    def init(self, now, cx, cy, w=None, h=None):
        self._ax, self._ay = _Axis(cx), _Axis(cy)
        self.w, self.h = w, h
        self.ts = now
        self.trusted = 0

    @property
    def position(self):
        return (self._ax.x, self._ay.x) if self.initialized else None

    @property
    def velocity(self):
        return (self._ax.v, self._ay.v) if self.initialized else (0.0, 0.0)

    def trusted_velocity(self):
        """The object's own velocity (frames/s), only once it was measured on enough
        motion-compensated frames; None otherwise."""
        if not self.initialized or self.trusted < TRUST_UPDATES:
            return None
        return self.velocity

    def sigmas(self):
        return (self._ax.sigma(), self._ay.sigma()) if self.initialized else (1.0, 1.0)

    def predict(self, now, shift=(0.0, 0.0), coasting=False):
        if not self.initialized:
            return
        dt = max(0.0, now - self.ts) if self.ts is not None else 0.0
        damp = math.exp(-dt / COAST_DAMP_S) if coasting else 1.0
        self._ax.predict(dt, shift[0], damp)
        self._ay.predict(dt, shift[1], damp)
        self.ts = now

    def update(self, cx, cy, w, h, motion_known=True):
        size = max(w, h)
        r = (R_FLOOR + R_SIZE * size) ** 2
        self._ax.update(cx, r)
        self._ay.update(cy, r)
        self.w = w if self.w is None else 0.7 * self.w + 0.3 * w
        self.h = h if self.h is None else 0.7 * self.h + 0.3 * h
        if motion_known:
            self.trusted += 1
        else:
            # the camera may have moved without us knowing by how much: the "velocity" may be
            # our own pan, so it is not trusted again until it is re-measured
            self.trusted = 0

    def forget_velocity(self, pos_var=None):
        """After a gap or cut: keep where it was, forget how it moved, widen the uncertainty."""
        if not self.initialized:
            return
        for a in (self._ax, self._ay):
            a.v, a.pxv, a.pvv = 0.0, 0.0, P0_VEL
            if pos_var is not None:
                a.pxx = max(a.pxx, pos_var)
        self.trusted = 0

    def scale_about_centre(self, ratio):
        """Zoom changed by `ratio`: everything moves away from (or towards) the centre."""
        if not self.initialized:
            return
        for a in (self._ax, self._ay):
            a.x = 0.5 + (a.x - 0.5) * ratio
            a.v *= ratio
        if self.w is not None:
            self.w *= ratio
            self.h *= ratio
        self.trusted = 0
