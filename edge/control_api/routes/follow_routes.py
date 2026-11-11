"""Auto-follow and the clickable box overlay."""

import time

from fastapi import APIRouter, Depends

from ..deps import DEFAULT_CAM, cam_of, clamp, error, json_body

STALE_DETECTIONS_S = 3.0
FOLLOW_STATES = ("tracking", "searching", "holding", "lost", "off")


def _box_hint(raw):
    """The clicked box (x, y, w, h as 0..1 of the picture), or None if missing or malformed.
    Lets the worker find a target whose track id changed between the click and its arrival."""
    if not isinstance(raw, dict):
        return None
    try:
        box = {k: float(raw[k]) for k in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError):
        return None
    if not all(0.0 <= v <= 1.0 for v in box.values()) or box["w"] <= 0 or box["h"] <= 0:
        return None
    return box


def build(live, annotate=None):
    r = APIRouter()

    @r.post("/set_follow_target")
    def set_follow_target(data=Depends(json_body)):
        """Website: the user clicked a box. Also the worker: it re-locked onto a new id."""
        data = data or {}
        if data.get("track_id") is None:
            error(400, "track_id required")
        try:
            track_id = int(data["track_id"])
        except (TypeError, ValueError):
            error(400, "invalid track_id")
        target = {"track_id": track_id, "class_id": data.get("class_id"), "ts": time.time()}
        box = _box_hint(data.get("box"))
        if box:
            target["box"] = box
        with live.lock:
            live.follow_targets[cam_of(data)] = target
        return {"status": "ok", "follow": target}

    @r.post("/stop_follow")
    def stop_follow(data=Depends(json_body)):
        cam = cam_of(data)
        with live.lock:
            live.follow_targets.pop(cam, None)
            live.follow_cmds[cam] = {"pan": 0, "tilt": 0, "active": False, "ts": time.time()}
        live.changed(cam)                       # the remote hears it at once (long-poll)
        return {"status": "ok"}

    @r.get("/get_follow_target")
    def get_follow_target(camera_id: str = DEFAULT_CAM):
        with live.lock:
            return dict(live.follow_targets.get(camera_id) or {})

    @r.post("/set_follow_cmd")
    def set_follow_cmd(data=Depends(json_body)):
        data = data or {}
        cam = cam_of(data)
        cmd = {"pan": clamp(data.get("pan", 0), -100, 100),
               "tilt": clamp(data.get("tilt", 0), -100, 100),
               "active": bool(data.get("active", True)),
               "ts": time.time()}
        if data.get("state") in FOLLOW_STATES:
            cmd["state"] = data["state"]
        with live.lock:
            was_active = bool((live.follow_cmds.get(cam) or {}).get("active"))
            live.follow_cmds[cam] = cmd
            if not cmd["active"]:
                # The worker lost or stopped the target: clear it, but only if the report is
                # about the CURRENT target, so a late message can't wipe a newer click.
                reported = data.get("track_id")
                cur = live.follow_targets.get(cam)
                if cur and (reported is None or cur.get("track_id") == reported):
                    live.follow_targets.pop(cam, None)
        if cmd["active"] or was_active:         # the remote hears it at once (long-poll); repeated
            live.changed(cam)                   # "not following" reports don't wake it
        return {"status": "ok"}

    @r.get("/get_follow_status")
    def get_follow_status(camera_id: str = DEFAULT_CAM):
        with live.lock:
            tgt = live.follow_targets.get(camera_id)
            cmd = live.follow_cmds.get(camera_id, {})
        return {"following": tgt is not None, "target": tgt,
                "active": bool(cmd.get("active")) if tgt is not None else False,
                # what the worker is doing: tracking / searching / holding (no video) / lost
                "state": cmd.get("state")}

    @r.post("/push_detections")
    def push_detections(data=Depends(json_body)):
        data = data or {}
        with live.lock:
            live.detections[cam_of(data)] = {"boxes": data.get("boxes", []), "w": data.get("w", 1920),
                                             "h": data.get("h", 1080), "ts": time.time()}
        return {"status": "ok"}

    @r.get("/get_detections")
    def get_detections(camera_id: str = DEFAULT_CAM):
        """Stale (worker stopped) -> empty, so the overlay clears instead of freezing."""
        with live.lock:
            d = live.detections.get(camera_id)
        if not d or time.time() - d.get("ts", 0) > STALE_DETECTIONS_S:
            return {"boxes": [], "w": 1920, "h": 1080}
        return annotate(camera_id, d) if annotate else d      # sizes, while measuring is on

    return r
