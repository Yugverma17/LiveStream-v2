"""Measuring objects: the portal's on/off switch and its settings, the ruler, and the sizes
put on detection boxes. The sums are in measure.py; this gathers what they need.

Off (the default) nothing is measured and the remote is not asked for the drone's data.
On, the remote reads the drone's telemetry (its own UDP datalink, or Mission Planner's add-on
when the datalink is on Bluetooth) and the drone's height and GPS are used as soon as they
arrive; nothing to pick. A height typed in the portal is only the fallback, for when no drone
data comes (a camera on a pole or a stand, a drone without telemetry, or still on the ground).
"""

import math
import time

from fastapi import APIRouter, Depends

from .. import measure
from ..deps import DEFAULT_CAM, cam_of, error, json_body

MIN_HEIGHT_M, MAX_HEIGHT_M = 0.1, 500.0      # typed in: the CAMERA's height (0.1: drone on the floor)
MIN_DRONE_M = 2.0                           # from the drone: lower than this it is on the ground
STALE_S = 5.0                               # camera angle / drone height older than this: not used
KINDS = ("ground", "height")
CAL_KEPT = 10                               # calibration measurements kept per camera and view
CAL_ZOOM_NEAR = 1.3                         # ZR10 optical zoom: use ones made within this zoom ratio
PROBLEM_MAX = 400                           # the remote's "why no height" (with the Mission Planner address)


def settings_of(config):
    """The measuring settings in a camera's config, with defaults. (An older "height_source"
    saved there is ignored: the drone's own data is always used when it comes.)"""
    m = (config or {}).get("measure") or {}
    return {"on": bool(m.get("on")), "height": m.get("height"), "yaw_flipped": bool(m.get("yaw_flipped"))}


def wants_telemetry(config):
    """True while the remote should read the drone's data: whenever measuring is on."""
    return settings_of(config)["on"]


class Measurer:
    def __init__(self, store, live):
        self.store, self.live = store, live

    def settings(self, cam):
        return settings_of(self.store.config(cam))

    def drone_height(self, status, now):
        """The drone's height from its telemetry, if the remote reported it lately."""
        drone = status.get("drone")
        if not isinstance(drone, dict) or now - status.get("drone_ts", 0) > STALE_S:
            return None
        return drone.get("height")

    def drone_problem(self, status, now):
        """Why the remote gets no height from the drone, in its words, if it said so lately."""
        drone = status.get("drone")
        if not isinstance(drone, dict) or now - status.get("drone_ts", 0) > STALE_S:
            return None
        return drone.get("problem")

    def drone_position(self, status, now):
        """{"lat", "lon", "heading"} of the drone from its telemetry, as much as the remote
        reported lately (heading may be missing: not every flight controller sends it)."""
        drone = status.get("drone")
        if not isinstance(drone, dict) or now - status.get("drone_ts", 0) > STALE_S:
            return None
        pos = {k: drone[k] for k in ("lat", "lon", "heading") if drone.get(k) is not None}
        if "lat" not in pos or "lon" not in pos or (pos["lat"] == 0 and pos["lon"] == 0):
            return None                         # 0, 0: the GPS has no fix yet
        return pos

    # ------------------------------------------------------------ lens calibration
    def calibrations(self, cam):
        """{"<model>/<view>": [{"k", "zoom", "ts"}, ...]} kept for this camera."""
        cal = (self.store.config(cam) or {}).get("measure_cal")
        return cal if isinstance(cal, dict) else {}

    def factor(self, cam, model, picture, zoom):
        """(field-of-view factor, how many measurements it comes from) for this camera, view and
        zoom; (1.0, 0) when not calibrated. The middle one of them (one bad try doesn't count).
        A ZT6 only zooms digitally, which scales exactly: one factor fits every zoom; the ZR10's
        optical zoom may not: there, ones made at about this zoom come first."""
        samples = [s for s in self.calibrations(cam).get(_cal_key(model, picture), [])
                   if isinstance(s, dict) and isinstance(s.get("k"), (int, float))]
        if model == "ZR10":
            near = [s for s in samples
                    if abs(math.log(max(1.0, float(s.get("zoom") or 1.0)) / zoom)) <= math.log(CAL_ZOOM_NEAR)]
            samples = near or samples
        if not samples:
            return 1.0, 0
        ks = sorted(float(s["k"]) for s in samples)
        mid = len(ks) // 2
        k = ks[mid] if len(ks) % 2 else (ks[mid - 1] + ks[mid]) / 2
        return k, len(ks)

    def view(self, cam, frame=None, now=None, calibrated=True):
        """(View, None, what it is built from), or (None, why not, {}). calibrated=False: with
        SIYI's lens figure as it is (for working out a calibration)."""
        now = time.time() if now is None else now
        s = self.settings(cam)
        if not s["on"]:
            return None, "Measuring is off", {}
        with self.live.lock:
            st = dict(self.live.gimbal_status.get(cam) or {})
        if st.get("pitch") is None or now - st.get("ts", 0) > STALE_S:
            return None, "Waiting for the camera's angle (is the remote connected?)", {}
        chosen = (self.store.config(cam) or {}).get("camera_model")
        model = chosen if chosen in ("ZR10", "ZT6") else st.get("detected_model") or st.get("model")
        picture = (st.get("view") or st.get("image_type")) if model == "ZT6" else None
        if model not in ("ZR10", "ZT6"):
            return None, "Camera model not known: pick it under 'Camera on this drone'", {}
        if picture == "split":
            return None, "Switch to Main or Thermal view to measure", {}
        hfov = measure.HFOV_1X.get((model, picture))
        if hfov is None:
            return None, "ZT6: press Main or Thermal (Gimbal tab, Thermal camera) so the view is known", {}
        zoom = 1.0 if picture == "thermal" else float(st.get("zoom") or 1.0)
        # the drone's own height when it comes (and is flying), else the typed one
        flown = self.drone_height(st, now)
        if flown is not None and flown >= MIN_DRONE_M:
            height, source = flown, "drone"
        elif s["height"] is not None:
            height, source = s["height"], "typed"
        elif flown is not None:
            return None, (f"The drone is on the ground (under {MIN_DRONE_M:g} m): measuring starts once it "
                          f"flies, or type the camera's height"), {}
        else:
            why = self.drone_problem(st, now)       # what the remote sees on the drone's link
            return None, ("No height from the drone yet" + (f": {why}" if why else "") +
                          ". Or type the camera's height"), {}
        w, h = frame or (1920, 1080)
        k, n = self.factor(cam, model, picture, zoom) if calibrated else (1.0, 0)
        using = {"height": round(float(height), 2), "pitch": st["pitch"], "zoom": zoom, "model": model,
                 "view": picture, "lens": {"factor": round(k, 4), "from": n}, "height_from": source}
        err = measure.HEIGHT_ERR_M if source == "drone" else measure.typed_height_err(height)
        fov_err = measure.FOV_ERR_CALIBRATED if n >= 2 else measure.FOV_ERR
        return measure.View(height, st["pitch"], hfov * k, zoom, w, h, err, fov_err), None, using

    def annotate(self, cam, detections):
        """The detections with a "size" on each box that can be measured (measuring on)."""
        if not self.settings(cam)["on"]:
            return detections
        view, _, _ = self.view(cam, (detections.get("w") or 1920, detections.get("h") or 1080))
        if view is None:
            return detections
        boxes = []
        for b in detections.get("boxes") or []:
            size = measure.box_size(view, b) if isinstance(b, dict) else None
            boxes.append(dict(b, size=size) if size else b)
        return dict(detections, boxes=boxes)


def build(store, live, measurer):
    r = APIRouter()

    @r.get("/get_measure")
    def get_measure(camera_id: str = DEFAULT_CAM):
        now = time.time()
        view, reason, using = measurer.view(camera_id, now=now)
        with live.lock:
            st = dict(live.gimbal_status.get(camera_id) or {})
        return {**measurer.settings(camera_id), "ready": view is not None, "reason": reason, "using": using,
                "drone_height": measurer.drone_height(st, now),
                "drone_position": measurer.drone_position(st, now)}

    @r.post("/set_measure")
    def set_measure(data=Depends(json_body)):
        data = data or {}
        cam = cam_of(data)
        s = measurer.settings(cam)
        if "on" in data:
            s["on"] = bool(data["on"])
        if "height" in data:
            height = _number(data["height"])
            if height is None or not MIN_HEIGHT_M <= height <= MAX_HEIGHT_M:
                error(400, f"height: {MIN_HEIGHT_M:g} to {MAX_HEIGHT_M:g} m")
            s["height"] = height
        if "yaw_flipped" in data:
            s["yaw_flipped"] = bool(data["yaw_flipped"])
        store.update_config(cam, {"measure": s})
        live.changed(cam)                       # the remote hears at once whether to read the drone
        return {"status": "ok", "measure": s}

    @r.post("/measure_points")
    def measure_points(data=Depends(json_body)):
        """The ruler: two points of the picture (x, y as 0..1), "ground": both on the ground;
        "height": a on the ground, b straight above it."""
        data = data or {}
        if data.get("kind") not in KINDS:
            error(400, f"kind: {', '.join(KINDS)}")
        a, b = _point(data.get("a")), _point(data.get("b"))
        if a is None or b is None:
            error(400, "a and b: x and y, 0..1")
        w, h = _number(data.get("w")), _number(data.get("h"))
        frame = (w, h) if w and h and w > 0 and h > 0 else None
        view, reason, using = measurer.view(cam_of(data), frame)
        if view is None:
            return {"ok": False, "reason": reason}
        got = measure.measure_points(view, data["kind"], a, b)
        if got is None:
            return {"ok": False, "reason": _why_not(view, data["kind"], a, b)}
        return {"ok": True, "kind": data["kind"], "using": using, **got}

    @r.post("/measure_locate")
    def measure_locate(data=Depends(json_body)):
        """Where one point on the ground ("point": x, y as 0..1) is from the drone: how far along
        the ground, how far below and in a straight line; with the drone's GPS position and
        heading also its direction and latitude/longitude."""
        data = data or {}
        point = _point(data.get("point"))
        if point is None:
            error(400, "point: x and y, 0..1")
        w, h = _number(data.get("w")), _number(data.get("h"))
        frame = (w, h) if w and h and w > 0 and h > 0 else None
        cam = cam_of(data)
        now = time.time()
        view, reason, using = measurer.view(cam, frame, now=now)
        if view is None:
            return {"ok": False, "reason": reason}
        with live.lock:
            st = dict(live.gimbal_status.get(cam) or {})
        # the GPS position only goes with the drone's own height: a typed height means the
        # camera isn't where the drone's GPS says (or the drone isn't flying)
        drone = measurer.drone_position(st, now) if using["height_from"] == "drone" else None
        got = measure.locate(view, point, drone, _number(st.get("yaw")), measurer.settings(cam)["yaw_flipped"])
        if got is None:
            return {"ok": False, "reason": _why_not(view, "ground", point, point)}
        out = {"ok": True, "using": using, **got, "drone": drone}
        if "lat" not in got:
            out["no_position"] = _why_no_position(using["height_from"], drone, st)
        else:
            out["compass"] = measure.compass(got["bearing"])
        return out

    @r.post("/measure_calibrate")
    def measure_calibrate(data=Depends(json_body)):
        """Lens calibration: a ruler measurement (as for /measure_points) of something whose real
        length is known ("true_length", metres): the field-of-view factor that makes it right is
        kept for this camera and view. {"reset": true}: forget them all for this camera."""
        data = data or {}
        cam = cam_of(data)
        if data.get("reset"):
            store.update_config(cam, {"measure_cal": {}})
            return {"ok": True, "factor": 1.0, "from": 0}
        if data.get("kind") not in KINDS:
            error(400, f"kind: {', '.join(KINDS)}")
        a, b = _point(data.get("a")), _point(data.get("b"))
        true_m = _number(data.get("true_length"))
        if a is None or b is None:
            error(400, "a and b: x and y, 0..1")
        if true_m is None or not 0.05 <= true_m <= 1000:
            error(400, "true_length: the real length in metres (0.05 to 1000)")
        w, h = _number(data.get("w")), _number(data.get("h"))
        frame = (w, h) if w and h and w > 0 and h > 0 else None
        view, reason, using = measurer.view(cam, frame, calibrated=False)
        if view is None:
            return {"ok": False, "reason": reason}
        k = measure.solve_fov_factor(view, data["kind"], a, b, true_m)
        if k is None:
            return {"ok": False, "reason": "That measurement can't be matched to the real length: check both taps "
                                           "are on the floor (Height: floor first), the camera height is right, and "
                                           "the object is within reach"}
        key = _cal_key(using["model"], using["view"])
        cal = measurer.calibrations(cam)
        cal[key] = (cal.get(key, []) + [{"k": round(k, 5), "zoom": using["zoom"], "ts": time.time()}])[-CAL_KEPT:]
        store.update_config(cam, {"measure_cal": cal})
        factor, n = measurer.factor(cam, using["model"], using["view"], using["zoom"])
        return {"ok": True, "this": round(k, 4), "factor": round(factor, 4), "from": n, "key": key}

    return r


def _cal_key(model, picture):
    return f"{model}/{picture or 'main'}"


def _why_not(view, kind, a, b):
    """Why the ruler can't measure these two taps, in words that say what to do."""
    # the floor is only measured where the line of sight meets it steeply enough: from this high,
    # that is the floor within this distance (tilting the camera doesn't change it)
    reach = measure.floor_reach(view)
    too_far = (f"That floor point is too far for a camera {view.height:g} m up: from this height only the "
               f"floor within about {reach:.1f} m can be measured. Go closer, or raise the camera"
               if reach < 10 else
               f"That floor point is too far for a camera {view.height:g} m up: from this height only the "
               f"floor within about {reach:.0f} m can be measured. Go closer, or raise the camera")
    ground_first = "Can't measure that: tap the ground first, then the top straight above it"
    floor = [a, b] if kind == "ground" else [a]
    for p in floor:
        if not measure.reaches_floor(view, p):
            # at or above eye level it isn't the floor at all; below it, the floor is too far away
            if view.ray(*p)[2] <= 0:
                return ground_first if kind == "height" else ("Both taps must be on the ground, below the "
                                                              "camera's eye level")
            return too_far
    return ground_first


def _why_no_position(height_from, drone, status):
    """Why a located point has no latitude/longitude, in words that say what to do."""
    if height_from != "drone":
        return ("Latitude/longitude needs the drone's own data (its GPS comes with its height); measuring "
                "with the typed height until it arrives")
    if drone is None:
        return "No GPS position from the drone yet (no fix, or the remote isn't reading it)"
    if drone.get("heading") is None:
        return "The drone sends no compass heading, so the direction can't be worked out"
    if _number(status.get("yaw")) is None:
        return "Waiting for the camera's left/right angle"
    return "No position"


def drone_report(raw):
    """What the remote says about the drone, cleaned: {"height", and if known "lat", "lon",
    "heading"}, or {"problem": why it has no height}; None when it says neither."""
    if not isinstance(raw, dict):
        return None
    if _number(raw.get("height")) is None:
        why = raw.get("problem")
        return {"problem": why[:PROBLEM_MAX]} if isinstance(why, str) and why.strip() else None
    out = {"height": _number(raw["height"])}
    for k in ("lat", "lon", "heading"):
        if _number(raw.get(k)) is not None:
            out[k] = _number(raw[k])
    return out


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _point(p):
    if not isinstance(p, dict):
        return None
    x, y = _number(p.get("x")), _number(p.get("y"))
    if x is None or y is None or not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        return None
    return (x, y)
