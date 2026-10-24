"""Manual camera control, one-shot actions, presets and the gimbal's live readout.

The remote polls GET /get_gimbal_cmd every 0.1 s and gets everything for that cycle in
one reply. One-shot actions (centre, focus, zoom/angle targets, save-preset) are popped
on read, so each fires exactly once.
"""

import time

from fastapi import APIRouter, Depends

from ..deps import DEFAULT_CAM, cam_of, clamp, error, json_body


def build(store, live):
    r = APIRouter()

    @r.post("/set_gimbal_cmd")
    def set_gimbal_cmd(data=Depends(json_body)):
        if not data:
            error(400, "Invalid request")
        cmd = {"pan": clamp(data.get("pan", 0), -100, 100),
               "tilt": clamp(data.get("tilt", 0), -100, 100),
               "zoom": clamp(data.get("zoom", 0), -1, 1),
               "ts": time.time()}
        with live.lock:
            live.gimbal_cmds[cam_of(data)] = cmd
        return {"status": "ok", "cmd": cmd}

    @r.post("/gimbal_center")
    def gimbal_center(data=Depends(json_body)):
        live.set_one_shot("center", cam_of(data), True)
        return {"status": "ok"}

    @r.post("/gimbal_focus")
    def gimbal_focus(data=Depends(json_body)):
        data = data or {}
        try:
            x, y = int(data.get("touch_x", 0)), int(data.get("touch_y", 0))
        except (TypeError, ValueError):
            error(400, "invalid touch_x/touch_y")
        live.set_one_shot("focus", cam_of(data), {"touch_x": max(0, x), "touch_y": max(0, y)})
        return {"status": "ok"}

    @r.post("/set_gimbal_zoom_target")
    def set_gimbal_zoom_target(data=Depends(json_body)):
        data = data or {}
        try:
            zoom = float(data.get("zoom", 1))
        except (TypeError, ValueError):
            error(400, "invalid zoom")
        live.set_one_shot("zoom_target", cam_of(data), max(1.0, min(30.0, zoom)))
        return {"status": "ok"}

    @r.post("/set_gimbal_attitude_target")
    def set_gimbal_attitude_target(data=Depends(json_body)):
        data = data or {}
        try:
            yaw, pitch = float(data.get("yaw", 0)), float(data.get("pitch", 0))
        except (TypeError, ValueError):
            error(400, "invalid yaw/pitch")
        live.set_one_shot("attitude_target", cam_of(data), {"yaw": yaw, "pitch": pitch})
        return {"status": "ok"}

    # ---------------------------------------------------------------- presets
    @r.post("/gimbal_request_save_preset")
    def gimbal_request_save_preset(data=Depends(json_body)):
        """Step 1: the website asks. The remote then reads the gimbal's TRUE angle and
        calls /gimbal_save_preset (step 2)."""
        data = data or {}
        if not data.get("preset_id"):
            error(400, "preset_id required")
        live.set_one_shot("save_preset_request", cam_of(data),
                          {"preset_id": data["preset_id"], "name": data.get("name", "Preset")})
        return {"status": "ok"}

    @r.post("/gimbal_save_preset")
    def gimbal_save_preset(data=Depends(json_body)):
        data = data or {}
        if not data.get("preset_id"):
            error(400, "preset_id required")
        store.save_preset(cam_of(data), data["preset_id"], data.get("name", "Preset"),
                          float(data.get("yaw", 0)), float(data.get("pitch", 0)))
        return {"status": "ok"}

    @r.post("/gimbal_recall_preset")
    def gimbal_recall_preset(data=Depends(json_body)):
        data = data or {}
        preset = store.presets(cam_of(data)).get(data.get("preset_id"))
        if not preset:
            error(404, "preset not found")
        live.set_one_shot("attitude_target", cam_of(data), {"yaw": preset["yaw"], "pitch": preset["pitch"]})
        return {"status": "ok"}

    @r.post("/remove_gimbal_preset")
    def remove_gimbal_preset(data=Depends(json_body)):
        data = data or {}
        store.remove_preset(cam_of(data), data.get("preset_id"))
        return {"status": "ok"}

    @r.get("/get_gimbal_presets")
    def get_gimbal_presets(camera_id: str = DEFAULT_CAM):
        return store.presets(camera_id)

    # ---------------------------------------------------------------- readout
    @r.post("/report_gimbal_status")
    def report_gimbal_status(data=Depends(json_body)):
        data = data or {}
        entry = {"ts": time.time()}
        for k in ("yaw", "pitch", "zoom"):
            if k in data:
                entry[k] = data[k]
        cam = cam_of(data)
        with live.lock:
            live.gimbal_status[cam] = {**live.gimbal_status.get(cam, {}), **entry}
        return {"status": "ok"}

    @r.get("/get_gimbal_status")
    def get_gimbal_status(camera_id: str = DEFAULT_CAM):
        with live.lock:
            return dict(live.gimbal_status.get(camera_id, {}))

    # ---------------------------------------------------------------- the remote's poll
    @r.get("/get_gimbal_cmd")
    def get_gimbal_cmd(camera_id: str = DEFAULT_CAM):
        with live.lock:
            live.remote_seen[camera_id] = time.time()     # "remote connected" status light
            cmd = dict(live.gimbal_cmds.get(camera_id, {"pan": 0, "tilt": 0, "zoom": 0, "ts": 0}))
            cmd["center"] = live.one_shot["center"].pop(camera_id, False)
            for kind in ("focus", "zoom_target", "attitude_target", "save_preset_request"):
                cmd[kind] = live.one_shot[kind].pop(camera_id, None)
            cmd["follow"] = live.follow_cmds.get(camera_id)   # the remote arbitrates
            # this server's clock: the "ts" values above are on it, so the remote judges how old a
            # command is against this, not its own clock (which may be off on an MK15)
            cmd["now"] = time.time()
        return cmd

    return r
