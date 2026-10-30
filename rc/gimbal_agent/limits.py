"""Which sides the gimbal can't turn any further: the portal draws a red edge on that side.

The end stops aren't the same on every camera and firmware (a ZR10 turns 135 or 160 degrees
either way, a ZT6 270), so they aren't written down here: an end stop is where the gimbal is
being pushed one way and its angle stays put. The side is the one it was pushed towards
(pan > 0 right, tilt > 0 up, as the portal sends them), so the camera's own angle signs don't
matter. It stays marked while the gimbal stays at that angle, also after the push ends, and
goes as soon as the angle moves away.
"""

MIN_SPEED = 15          # slower pushes (small drags, gentle auto-follow) may barely move it
STILL_DEG = 0.3         # moved less than this while pushed: it's at the end
STILL_FOR_S = 0.8       # ...for at least this long
SETTLE_S = 0.2          # the push needs this long to reach the gimbal and get it going
LEAVE_DEG = 1.5         # this far from where it stopped: no longer at the end
KEEP_S = 3.0            # angle readings kept

AXES = (("yaw", "pan", "right", "left"), ("pitch", "tilt", "up", "down"))


def _diff(a, b):
    """a - b in degrees, the short way round (yaw may wrap at 180)."""
    return (a - b + 180.0) % 360.0 - 180.0


class LimitWatch:
    def __init__(self):
        self.push = {"pan": (0, 0.0), "tilt": (0, 0.0)}    # axis -> (direction, since)
        self.samples = []                                  # (time, yaw, pitch)
        self.stuck = {}                                    # side -> angle where it stopped

    def drive(self, pan, tilt, now):
        """The speed just sent to the gimbal (control loop)."""
        for axis, speed in (("pan", pan), ("tilt", tilt)):
            d = (1 if speed > 0 else -1) if abs(speed) >= MIN_SPEED else 0
            if d != self.push[axis][0]:
                self.push[axis] = (d, now)

    def pushing(self):
        return any(d for d, _ in self.push.values())

    def sample(self, att, now):
        """A fresh angle reading ({"yaw", "pitch"} or None); returns the sides at an end stop."""
        if not att:
            return self.sides()
        self.samples = [s for s in self.samples if now - s[0] <= KEEP_S] + [(now, att["yaw"], att["pitch"])]
        for angle, axis, plus, minus in AXES:
            value = att[angle]
            for side in (plus, minus):
                if side in self.stuck and abs(_diff(value, self.stuck[side])) > LEAVE_DEG:
                    del self.stuck[side]
            d, since = self.push[axis]
            if not d:
                continue
            side = plus if d > 0 else minus
            idx = 1 if angle == "yaw" else 2
            # the latest reading at least STILL_FOR_S old, taken while this push was under way
            old = [s for s in self.samples if s[0] >= since + SETTLE_S and now - s[0] >= STILL_FOR_S - 0.05]
            if not old:
                continue
            if abs(_diff(value, old[-1][idx])) < STILL_DEG:
                self.stuck[side] = value
            else:
                self.stuck.pop(side, None)          # it's still turning that way
        return self.sides()

    def sides(self):
        return sorted(self.stuck)
