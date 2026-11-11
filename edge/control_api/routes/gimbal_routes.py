"""Manual camera control, one-shot actions, presets and the gimbal's live readout.

The remote polls GET /get_gimbal_cmd and gets everything for that cycle in one reply.
With ?wait=<s> (new remotes) the poll is held open until something changes (a command, a
one-shot, a follow command) or `wait` runs out (at most MAX_WAIT_S), so a press in the
portal reaches the remote at once instead of at its next 0.1 s poll; without `wait` it
answers at once, as before. One-shot actions (centre, focus, zoom/angle targets,
save-preset) are popped on read, so each fires exactly once.

Control delay: the portal stamps each command with its own id and a sequence number, this
server stamps when it got it ("ts"), and the remote says on its next poll when it applied
it (?applied_ts=..&applied_at=.., this server's clock): get_gimbal_status shows the result.
"""

import asyncio
import math
import time

from fastapi import APIRouter, Depends

from ..deps import DEFAULT_CAM, cam_of, clamp, error, json_body
from .measure_routes import drone_report, wants_telemetry

IMAGE_TYPES = ("thermal", "wide", "split")      # what the remote maps to SIYI image types
MAX_WAIT_S = 1.0                                # longest a remote's poll is held open
RECENT_CMDS = 50                                # commands remembered for the delay readout
LIMIT_SIDES = ("left", "right", "up", "down")    # end stops the remote reports
LIMIT_STALE_S = 5.0                             # older than this: not shown any more
DRONE_STALE_S = 5.0                             # the drone's height, read by the remote


def build(store, live):
    r = APIRouter()
    recent = {}                         # cam -> {ts: (client, seq)} of the latest commands

    @r.post("/set_gimbal_cmd")
    def set_gimbal_cmd(data=Depends(json_body)):
        if not data:
            error(400, "Invalid request")
        cmd = {"pan": clamp(data.get("pan", 0), -100, 100),
               "tilt": clamp(data.get("tilt", 0), -100, 100),
               "zoom": clamp(data.get("zoom", 0), -1, 1),
               "ts": time.time()}
        stamp = _stamp(data)
        cam = cam_of(data)
        with live.lock:
            live.gimbal_cmds[cam] = cmd
            if stamp:
                mine = recent.setdefault(cam, {})
                mine[cmd["ts"]] = stamp
                while len(mine) > RECENT_CMDS:
                    mine.pop(min(mine))
        live.changed(cam)                       # a waiting poll answers now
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

    # ---------------------------------------------------------------- thermal (ZT6 / ZT30)
    @r.post("/gimbal_measure_temp")
    def gimbal_measure_temp(data=Depends(json_body)):
        """Website: temperature at a point of the picture, x/y as 0..1 of its width/height.
        The remote measures it and answers through /report_temperature."""
        data = data or {}
        try:
            x, y = float(data.get("x")), float(data.get("y"))
        except (TypeError, ValueError):
            error(400, "x and y: 0..1")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            error(400, "x and y: 0..1")
        request_id = int(time.time() * 1000)
        live.set_one_shot("measure_temp", cam_of(data), {"x": x, "y": y, "request_id": request_id})
        return {"status": "ok", "request_id": request_id}

    @r.post("/report_temperature")
    def report_temperature(data=Depends(json_body)):
        data = data or {}
        result = {k: data.get(k) for k in ("ok", "temp", "x", "y", "nx", "ny", "request_id")}
        with live.lock:
            live.temps[cam_of(data)] = {**result, "ts": time.time()}
        return {"status": "ok"}

    @r.get("/get_temperature")
    def get_temperature(camera_id: str = DEFAULT_CAM):
        with live.lock:
            return dict(live.temps.get(camera_id) or {})

    @r.post("/gimbal_set_image_type")
    def gimbal_set_image_type(data=Depends(json_body)):
        """Main picture on a ZT6/ZT30: thermal, wide or split."""
        data = data or {}
        if data.get("image_type") not in IMAGE_TYPES:
            error(400, f"image_type: {', '.join(IMAGE_TYPES)}")
        cam = cam_of(data)
        live.set_one_shot("image_type", cam, data["image_type"])
        with live.lock:
            # remembered in the readout: the AI worker follows with this picture's optics
            live.gimbal_status[cam] = {**live.gimbal_status.get(cam, {}), "image_type": data["image_type"]}
        return {"status": "ok"}

    # ---------------------------------------------------------------- readout
    @r.post("/report_gimbal_status")
    def report_gimbal_status(data=Depends(json_body)):
        data = data or {}
        entry = {"ts": time.time()}
        # angle and zoom; what the camera is; on thermal cameras the picture's hottest/coldest
        # "view": the ZT6/ZT30's main picture (thermal / wide / split), so the portal shows
        # temperatures only where there is a thermal picture
        for k in ("yaw", "pitch", "zoom", "model", "zoom_max", "thermal", "scene_max", "scene_min",
                  "detected_model", "view"):
            if k in data:
                entry[k] = data[k]
        # sides the gimbal can't turn any further (the portal draws a red edge there); also
        # sent on its own, between readouts, while the gimbal is pushed
        if isinstance(data.get("at_limit"), list):
            entry["at_limit"] = [s for s in LIMIT_SIDES if s in data["at_limit"]]
            entry["limit_ts"] = entry["ts"]
        # the drone's height (and position) from its telemetry, while measuring is on
        if "drone" in data:
            entry["drone"] = drone_report(data["drone"])
            entry["drone_ts"] = entry["ts"]
        cam = cam_of(data)
        with live.lock:
            live.gimbal_status[cam] = {**live.gimbal_status.get(cam, {}), **entry}
        return {"status": "ok"}

    @r.get("/get_gimbal_status")
    def get_gimbal_status(camera_id: str = DEFAULT_CAM):
        with live.lock:
            st = dict(live.gimbal_status.get(camera_id, {}))
            # an MK15 that stopped reporting doesn't leave its red edge up
            if time.time() - st.pop("limit_ts", 0) > LIMIT_STALE_S:
                st.pop("at_limit", None)
            if time.time() - st.pop("drone_ts", 0) > DRONE_STALE_S:
                st.pop("drone", None)
            if camera_id in live.applied:
                # the latest command the remote applied: who sent it (client, seq), when this
                # server got it and when the remote applied it (this server's clock)
                st["control"] = dict(live.applied[camera_id])
        return st

    def note_applied(camera_id, applied_ts, applied_at):
        """The remote applied the command this server stamped `applied_ts`, at `applied_at`."""
        applied_ts, applied_at = _number(applied_ts), _number(applied_at)
        if applied_ts is None or applied_at is None or applied_ts <= 0 or applied_at <= 0:
            return
        with live.lock:
            client, seq = recent.get(camera_id, {}).get(applied_ts, (None, None))
            live.applied[camera_id] = {"client": client, "seq": seq, "received": applied_ts,
                                       "applied": applied_at,
                                       "delay_ms": round(max(0.0, applied_at - applied_ts) * 1000)}

    # ---------------------------------------------------------------- the remote's poll
    @r.get("/get_gimbal_cmd")
    async def get_gimbal_cmd(camera_id: str = DEFAULT_CAM, wait: str = None, applied_ts: str = None,
                             applied_at: str = None):
        # (all optional and read leniently: a bad value never costs the remote its commands)
        arrived = time.time()
        note_applied(camera_id, applied_ts, applied_at)
        with live.lock:
            live.remote_seen[camera_id] = arrived         # "remote connected" status light
        wait = min(max(_number(wait) or 0.0, 0.0), MAX_WAIT_S)
        if wait > 0 and not live.pending(camera_id):
            await _wait_for_change(camera_id, wait)
        return answer(camera_id, arrived)

    async def _wait_for_change(camera_id, wait):
        loop, woke = asyncio.get_running_loop(), asyncio.Event()

        def wake():                                       # called from any thread
            loop.call_soon_threadsafe(woke.set)
        live.add_waiter(camera_id, wake)
        try:
            if not live.pending(camera_id):               # (it may have changed while signing up)
                await asyncio.wait_for(woke.wait(), wait)
        except asyncio.TimeoutError:
            pass
        finally:
            live.remove_waiter(camera_id, wake)

    def answer(camera_id, arrived):
        with live.lock:
            live.remote_seen[camera_id] = time.time()
            live.remote_version[camera_id] = live.cmd_version.get(camera_id, 0)
            cmd = dict(live.gimbal_cmds.get(camera_id, {"pan": 0, "tilt": 0, "zoom": 0, "ts": 0}))
            cmd["center"] = live.one_shot["center"].pop(camera_id, False)
            for kind in ("focus", "zoom_target", "attitude_target", "save_preset_request", "measure_temp",
                         "image_type"):
                cmd[kind] = live.one_shot[kind].pop(camera_id, None)
            cmd["follow"] = live.follow_cmds.get(camera_id)   # the remote arbitrates
            # this server's clock: the "ts" values above are on it, so the remote judges how old a
            # command is against this, not its own clock (which may be off on an MK15)
            cmd["now"] = time.time()
            cmd["held"] = cmd["now"] - arrived            # how long the poll was held open here
        # the camera picked in the portal for this drone ("auto" or absent: the remote detects it)
        config = store.config(camera_id) or {}
        cmd["camera_model"] = config.get("camera_model")
        # measuring is on and wants the drone's own height: the remote reads its telemetry
        cmd["telemetry"] = wants_telemetry(config)
        return cmd

    return r


def _number(text):
    """A finite float from a query parameter, else None."""
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _stamp(data):
    """(client, seq) the portal put on a command, or None (older portals send neither)."""
    client, seq = data.get("client"), data.get("seq")
    if not isinstance(client, str) or not client or len(client) > 40:
        return None
    if isinstance(seq, bool) or not isinstance(seq, int):
        return None
    return client, seq
