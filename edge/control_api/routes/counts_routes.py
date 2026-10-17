"""Live counts and recording sessions.

Fixed here: the original had ONE reset flag for the whole server, so with two drones the
first worker to read it cleared it and the other never reset. Resets are now per camera.
The website's calls are unchanged: starting a session (or a reset with no camera_id)
resets every camera.
"""

import time

from fastapi import APIRouter, Depends

from ..deps import DEFAULT_CAM, cam_of, error, json_body


def build(store, live):
    r = APIRouter()

    def _all_camera_ids():
        ids = {c["id"] for c in store.cameras()} | set(live.counts) | set(live.worker_heartbeats)
        return ids or {DEFAULT_CAM}

    @r.get("/get_counts")
    def get_counts():
        with live.lock:
            return dict(live.counts)

    @r.post("/set_counts")
    def set_counts(data=Depends(json_body)):
        if not data:
            error(400, "Invalid request")
        with live.lock:
            live.counts[cam_of(data)] = data.get("counts", {})
        return {"status": "ok"}

    @r.post("/reset_counts")
    def reset_counts(data=Depends(json_body)):
        cams = {data["camera_id"]} if data and data.get("camera_id") else _all_camera_ids()
        with live.lock:
            for cam in cams:
                live.counts.pop(cam, None)
            live.reset_flags |= cams
        return {"status": "ok"}

    @r.get("/get_reset_flag")
    def get_reset_flag(camera_id: str = DEFAULT_CAM):
        """Read-and-clear, for THIS camera only."""
        with live.lock:
            flag = camera_id in live.reset_flags
            live.reset_flags.discard(camera_id)
        return {"reset": flag}

    @r.post("/start_session")
    def start_session(data=Depends(json_body)):
        with live.lock:
            live.session = {"active": True, "start": time.time()}
            cams = _all_camera_ids()
            for cam in cams:
                live.counts.pop(cam, None)
            live.reset_flags |= cams            # every worker resets its own counts
            start = live.session["start"]
        return {"status": "ok", "start": start}

    @r.post("/stop_session")
    def stop_session(data=Depends(json_body)):
        data = data or {}
        with live.lock:
            if not live.session["active"]:
                error(400, "No active session")
            session = {
                "id": f"sess_{int(time.time())}",
                "camera": data.get("camera", "All Cameras"),
                "camera_id": data.get("camera_id", ""),
                "start": live.session["start"],
                "end": time.time(),
                "model": data.get("model", ""),
                "conf": data.get("conf", 0.25),
                "classes": data.get("classes", []),
                "counts": dict(live.counts),       # every camera, as the original stored it
            }
            live.session = {"active": False, "start": live.session["start"]}
        store.add_session(session)
        return {"status": "ok", "session": session}

    @r.get("/get_session_status")
    def get_session_status():
        with live.lock:
            return {"active": live.session["active"], "start": live.session["start"]}

    @r.get("/get_sessions")
    def get_sessions():
        return store.sessions()

    @r.post("/save_session")
    def save_session(data=Depends(json_body)):
        """Called by an AI worker when it stops, with its own counts."""
        if not data:
            error(400, "Invalid request")
        session = {
            "id": f"sess_{int(time.time())}",
            "camera": data.get("camera", "ZR10 Main"),
            "camera_id": data.get("camera_id", DEFAULT_CAM),
            "start": data.get("start", time.time()),
            "end": time.time(),
            "model": data.get("model", "yolov8s.pt"),
            "conf": data.get("conf", 0.25),
            "classes": data.get("classes", []),
            "counts": data.get("counts", {}),
        }
        store.add_session(session)
        return {"status": "ok", "session": session}

    @r.post("/clear_sessions")
    def clear_sessions():
        store.clear_sessions()
        return {"status": "ok"}

    return r
