"""Health (no key, for load checks) and per-camera status (for the admin status lights)."""

import os
import time

from fastapi import APIRouter, Depends

from ..deps import json_body, cam_of

VERSION = "5.0"
WORKER_ALIVE_S = 15.0      # worker heartbeats every 5 s
REMOTE_ALIVE_S = 3.0       # the remote polls every 0.1 s
PUBLIC_IP_FILE = os.environ.get("AGROCAST_PUBLIC_IP_FILE", "/var/lib/agrocast/public_ip")


def configured_ip(path=None):
    """The public IP agrocast-boot wrote into this server's video config at its last boot."""
    try:
        with open(path or PUBLIC_IP_FILE, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def build_public():
    r = APIRouter()

    @r.get("/health")
    def health():
        return {"status": "running", "version": VERSION}

    return r


def build(store, live, probe):
    r = APIRouter()

    @r.post("/worker_heartbeat")
    def worker_heartbeat(data=Depends(json_body)):
        data = data or {}
        with live.lock:
            live.worker_heartbeats[cam_of(data)] = {**data, "ts": time.time()}
        return {"status": "ok"}

    @r.get("/status")
    def status():
        """One row per camera: is video arriving, is its AI worker alive, is its remote
        connected. Each check is independent; one failing shows as "unknown"."""
        now = time.time()
        paths = probe.paths()
        with live.lock:
            beats = dict(live.worker_heartbeats)
            seen = dict(live.remote_seen)
            session = dict(live.session)
        cameras = []
        for cam in store.cameras():
            beat = beats.get(cam["id"])
            remote_ts = seen.get(cam["id"])
            video = None if paths is None else paths.get(cam["stream"], {}).get("ready", False)
            ai_video = None if paths is None else paths.get(cam["ai_stream"], {}).get("ready", False)
            cameras.append({
                "id": cam["id"], "name": cam["name"],
                "video_in": video,
                "ai_video_out": ai_video,
                "viewers": None if paths is None else paths.get(cam["stream"], {}).get("readers", 0),
                "worker_alive": bool(beat and now - beat["ts"] < WORKER_ALIVE_S),
                "worker_uptime_s": beat.get("uptime_s") if beat else None,
                "remote_connected": bool(remote_ts and now - remote_ts < REMOTE_ALIVE_S),
            })
        return {"version": VERSION, "time": now, "mediamtx_reachable": paths is not None,
                "public_ip": configured_ip(),
                "session_active": session.get("active", False), "cameras": cameras}

    return r
