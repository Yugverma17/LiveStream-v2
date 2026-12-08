"""Sizes of things in the picture, without a laser: from how high the drone is, how far down
the camera looks and how much of the picture the thing covers.

A point of the picture is a line of sight from the camera. Where that line meets the ground
(taken as flat, `height` below the drone) is where the point is, so:

  * two points on the ground  -> the distance between them (length or width of anything
                                 lying or standing on the ground);
  * a point on the ground and one straight above it -> how tall the thing is;
  * a detection box           -> how wide it is across the picture and how tall, taking its
                                 bottom edge as where it stands.

The camera's up/down angle is the gimbal's own (it holds the camera level whatever the drone
does), left/right doesn't matter for a size, and the zoom sets how wide the picture sees.

Every answer comes with an error: the same sum done again with each input off by what it can
be off (ASSUMED below, not measured on a drone), added up. Looking near the horizon a small
angle error moves the ground point a long way, so nothing is measured there.
"""

import math

# Horizontal field of view at 1x, degrees: the same numbers the AI worker follows with
# (ai_worker/follow/params.py). The ZT6's thermal one is worked out from its 13 mm lens.
HFOV_1X = {("ZR10", None): 71.5, ("ZT6", "wide"): 84.5, ("ZT6", "thermal"): 32.9}

HEIGHT_ERR_M = 2.0          # drone height above the ground at the object (the drone's own reading)
TYPED_ERR = 0.05            # a height measured and typed in: 5% of it ...
TYPED_ERR_MIN_M = 0.02      # ... and at least 2 cm (a tape on the ground)


def typed_height_err(height):
    """How far off a typed-in height may be: a camera's height measured with a tape on the
    ground is good to a few cm, where the drone's own reading in flight may be off by metres."""
    return max(TYPED_ERR_MIN_M, TYPED_ERR * float(height))
PITCH_ERR_DEG = 1.0         # camera's up/down angle
FOV_ERR = 0.05              # field of view (SIYI gives the ZR10's lens as +-5%)
FOV_ERR_CALIBRATED = 0.015  # ... once calibrated against 2+ known lengths
CALIBRATE_RANGE = (0.8, 1.25)   # a lens figure off by more than this: the taps or height are wrong
TAP_ERR_PX = 2.0            # a point tapped on the video
BOX_ERR_PX = 3.0            # an edge of a detection box
MIN_DOWN_DEG = 3.0          # lines of sight flatter than this aren't measured
EDGE = 0.005                # a box this close to the picture's edge is cut off: no size


class View:
    """What the camera sees: drone height (m), gimbal pitch (degrees, down is negative),
    field of view at 1x, zoom, and the picture's size in pixels."""

    def __init__(self, height, pitch, hfov_1x, zoom=1.0, w=1920, h=1080, height_err=HEIGHT_ERR_M,
                 fov_err=FOV_ERR):
        self.height, self.pitch, self.hfov_1x = float(height), float(pitch), float(hfov_1x)
        self.zoom, self.w, self.h = max(1.0, float(zoom or 1.0)), float(w), float(h)
        self.height_err = float(height_err)         # how far off the height may be (the +- figure)
        self.fov_err = float(fov_err)               # ... and the lens's field of view

    def changed(self, **kw):
        new = View(self.height, self.pitch, self.hfov_1x, self.zoom, self.w, self.h, self.height_err,
                   self.fov_err)
        for k, v in kw.items():
            setattr(new, k, v)
        return new

    def ray(self, nx, ny):
        """Line of sight of a point (0..1 of the picture) as (forward, right, down)."""
        half = math.tan(math.radians(self.hfov_1x / 2.0)) / self.zoom
        a = (nx - 0.5) * 2.0 * half
        b = (ny - 0.5) * 2.0 * half * self.h / self.w
        down = math.radians(-self.pitch)
        return (math.cos(down) - b * math.sin(down), a, math.sin(down) + b * math.cos(down))

    def ground(self, nx, ny):
        """Where that point is on the ground, (forward, right) in metres from under the
        drone; None when the line of sight is too flat to say."""
        f, r, d = self.ray(nx, ny)
        if d <= 0 or math.degrees(math.asin(d / math.sqrt(f * f + r * r + d * d))) < MIN_DOWN_DEG:
            return None
        t = self.height / d
        return (t * f, t * r)


def reaches_floor(view, point, px_err=TAP_ERR_PX):
    """True if this point meets the floor steeply enough also with the inputs off by their
    errors (what with_error() tries): a point just inside MIN_DOWN_DEG can't be measured either."""
    x, y = point
    views = [view, view.changed(height=view.height + view.height_err),
             view.changed(pitch=view.pitch + PITCH_ERR_DEG),
             view.changed(hfov_1x=view.hfov_1x * (1 + view.fov_err))]
    points = [(x, y), (x + px_err / view.w, y), (x, y + px_err / view.h)]
    return all(v.ground(*point) is not None for v in views[1:]) and all(view.ground(*p) is not None for p in points)


def floor_reach(view):
    """How far away the floor can be measured from this camera height (also with the camera's
    angle off by PITCH_ERR_DEG): the line of sight must meet it at MIN_DOWN_DEG or more."""
    return view.height / math.tan(math.radians(MIN_DOWN_DEG + PITCH_ERR_DEG))


def ground_length(view, a, b):
    """Metres between two points that are both on the ground."""
    pa, pb = view.ground(*a), view.ground(*b)
    if pa is None or pb is None:
        return None
    return math.hypot(pa[0] - pb[0], pa[1] - pb[1])


def upright_height(view, foot, top):
    """How tall: `foot` is on the ground, `top` straight above it."""
    g = view.ground(*foot)
    if g is None:
        return None
    f, r, d = view.ray(*top)
    flat = math.hypot(f, r)
    if flat <= 0:
        return None
    return view.height - math.hypot(*g) / flat * d


def distance(view, point):
    """Metres along the ground from under the drone to a point on the ground."""
    g = view.ground(*point)
    return None if g is None else math.hypot(*g)


def with_error(fn, view, points, px_err):
    """(value, error) of fn(view, *points): the error is what the value changes by with each
    input off by its assumed error, added up (root of the squares)."""
    value = fn(view, *points)
    if value is None:
        return None
    tries = [(view.changed(height=view.height + view.height_err), points),
             (view.changed(pitch=view.pitch + PITCH_ERR_DEG), points),
             (view.changed(hfov_1x=view.hfov_1x * (1 + view.fov_err)), points)]
    dx, dy = px_err / view.w, px_err / view.h
    for i, (x, y) in enumerate(points):
        for moved in ((x + dx, y), (x, y + dy)):
            tries.append((view, points[:i] + [moved] + points[i + 1:]))
    total = 0.0
    for v, pts in tries:
        other = fn(v, *pts)
        if other is None:
            return None                         # on the brink of "too flat": not trusted
        total += (other - value) ** 2
    return value, math.sqrt(total)


def measure_points(view, kind, a, b):
    """The ruler: {"value", "err"} in metres for two tapped points, or None."""
    fn = {"ground": ground_length, "height": upright_height}[kind]
    got = with_error(fn, view, [tuple(a), tuple(b)], TAP_ERR_PX)
    if got is None or got[0] <= 0:
        return None
    out = {"value": round(got[0], 2), "err": round(got[1], 2)}
    if kind == "height":                        # and where its top is from the drone
        out["top_below"] = round(view.height - got[0], 2)   # negative: the top is above the camera
        out["horizontal"] = round(distance(view, tuple(a)), 2)
    return out


def box_size(view, box):
    """Size of a detection box (x, y, w, h as 0..1 of the picture, top-left corner):
    {"across", "tall", their errors, "dist"} in metres, or None (cut off by the picture's
    edge, or too close to the horizon)."""
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    if w <= 0 or h <= 0 or x < EDGE or y < EDGE or x + w > 1 - EDGE or y + h > 1 - EDGE:
        return None
    foot, top = (x + w / 2, y + h), (x + w / 2, y)
    across = with_error(ground_length, view, [(x, y + h), (x + w, y + h)], BOX_ERR_PX)
    tall = with_error(upright_height, view, [foot, top], BOX_ERR_PX)
    dist = distance(view, foot)
    if across is None or tall is None or dist is None or tall[0] <= 0:
        return None
    return {"across": round(across[0], 2), "across_err": round(across[1], 2),
            "tall": round(tall[0], 2), "tall_err": round(tall[1], 2), "dist": round(dist, 1)}


# ---------------------------------------------------------------- lens calibration
# The lens figures above are SIYI's (+-5%), and the Main view of a ZT6 may be cut from a wider
# picture. Measuring something of known length with the ruler shows how far off the figure
# is on this camera: the factor that makes that measurement come out right is saved and used.
def solve_fov_factor(view, kind, a, b, true_m):
    """The factor k for the field of view (hfov_1x * k) that makes this ruler measurement read
    true_m metres; None when no factor in CALIBRATE_RANGE does (taps not on the floor, a wrong
    height, or too far away)."""
    fn = {"ground": ground_length, "height": upright_height}[kind]

    def off(k):
        got = fn(view.changed(hfov_1x=view.hfov_1x * k), a, b)
        return None if got is None or got <= 0 else got - true_m

    lo, hi = CALIBRATE_RANGE
    ks = [lo + (hi - lo) * i / 50 for i in range(51)]
    offs = [off(k) for k in ks]
    for (k1, f1), (k2, f2) in zip(zip(ks, offs), zip(ks[1:], offs[1:])):
        if f1 is None or f2 is None:
            continue
        if f1 == 0:
            return k1
        if f1 * f2 < 0:                         # it crosses the true length here: narrow it down
            for _ in range(40):
                km = (k1 + k2) / 2
                fm = off(km)
                if fm is None:
                    break
                if f1 * fm <= 0:
                    k2 = km
                else:
                    k1, f1 = km, fm
            return (k1 + k2) / 2
    return None


# ---------------------------------------------------------------- where it is
# A point on the ground is also somewhere on the map: from the drone's GPS position, the way
# the camera faces (the drone's compass heading, turned by the gimbal's left/right angle) and
# how far along the ground the point is. SIYI gimbals count yaw from the drone's nose, a turn
# to the LEFT as plus (ArduPilot's SIYI driver turns its sign round for the same reason); a
# camera that counts it the other way is set to "flipped" in the portal.
GPS_ERR_M = 2.5             # the drone's GPS position (ASSUMED, a plain GPS without RTK)
HEADING_ERR_DEG = 3.0       # the drone's compass heading (ASSUMED)
YAW_ERR_DEG = 1.0           # the gimbal's left/right angle
EARTH_R_M = 6371008.8       # mean radius: distances here are short, the earth is flat enough


def camera_bearing(heading, yaw, flipped=False):
    """Compass bearing the camera faces (degrees, 0 = north, clockwise): the drone's heading
    turned by the gimbal's yaw (plus = left, unless flipped)."""
    return (float(heading) + (float(yaw) if flipped else -float(yaw))) % 360.0


def offset_position(lat, lon, bearing, metres):
    """(lat, lon) `metres` along the ground from (lat, lon) towards `bearing` (degrees)."""
    b = math.radians(bearing)
    north, east = metres * math.cos(b), metres * math.sin(b)
    lat2 = lat + math.degrees(north / EARTH_R_M)
    lon2 = lon + math.degrees(east / (EARTH_R_M * math.cos(math.radians(lat))))
    return lat2, (lon2 + 180.0) % 360.0 - 180.0


def compass(bearing):
    """'N', 'NE', ... for a bearing in degrees."""
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((bearing % 360.0) + 22.5) // 45 % 8]


def horizontal(view, point):
    """Metres along the ground from under the drone to a point on the ground."""
    return distance(view, point)


def straight(view, point):
    """Metres in a straight line from the camera to a point on the ground."""
    d = distance(view, point)
    return None if d is None else math.hypot(d, view.height)


def locate(view, point, drone=None, yaw=None, flipped=False, px_err=TAP_ERR_PX):
    """Where a point on the ground is from the drone: {"horizontal", "vertical", "straight",
    each with "<name>_err"} in metres, and with the drone's position (`drone`: {"lat", "lon",
    "heading"}) and the gimbal's yaw also {"bearing", "lat", "lon", "pos_err"} (pos_err: metres
    the position may be off, any direction). None when the point isn't on the ground in reach."""
    point = tuple(point)
    if not reaches_floor(view, point, px_err):
        return None
    hz = with_error(horizontal, view, [point], px_err)
    st = with_error(straight, view, [point], px_err)
    if hz is None or st is None:
        return None
    out = {"horizontal": round(hz[0], 2), "horizontal_err": round(hz[1], 2),
           "vertical": round(view.height, 2), "vertical_err": round(view.height_err, 2),
           "straight": round(st[0], 2), "straight_err": round(st[1], 2)}
    drone = drone or {}
    if None in (drone.get("lat"), drone.get("lon"), drone.get("heading"), yaw):
        return out
    fwd, right = view.ground(*point)
    bearing = (camera_bearing(drone["heading"], yaw, flipped) + math.degrees(math.atan2(right, fwd))) % 360.0
    lat, lon = offset_position(drone["lat"], drone["lon"], bearing, hz[0])
    across = hz[0] * math.radians(math.hypot(HEADING_ERR_DEG, YAW_ERR_DEG))   # the direction off
    pos_err = math.sqrt(GPS_ERR_M ** 2 + hz[1] ** 2 + across ** 2)
    out.update(bearing=round(bearing, 1), lat=round(lat, 7), lon=round(lon, 7), pos_err=round(pos_err, 1))
    return out
