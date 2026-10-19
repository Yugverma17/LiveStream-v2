"""The cameras on this server."""

import re

from fastapi import APIRouter, Depends

from ..deps import error, json_body

# Stream names become mediamtx paths and the camera id ("cam_<stream>"), which the website
# puts into page attributes: plain names only. Camera names are free text, kept short.
STREAM = re.compile(r"[A-Za-z0-9_\-]{1,64}")
MAX_NAME = 80


def _name(data):
    name = str(data["name"]).strip()
    if not name or len(name) > MAX_NAME:
        error(400, f"name: 1-{MAX_NAME} characters")
    return name


def build(store, live):
    r = APIRouter()

    @r.get("/get_cameras")
    def get_cameras():
        return store.cameras()

    @r.post("/add_camera")
    def add_camera(data=Depends(json_body)):
        """Idempotent: the id comes from the stream name, so adding the same stream twice
        updates that camera instead of creating a duplicate."""
        if not data or "name" not in data or "stream" not in data:
            error(400, "name and stream required")
        stream = str(data["stream"])
        ai_stream = str(data.get("ai_stream") or stream + "_ai")
        if not STREAM.fullmatch(stream) or not STREAM.fullmatch(ai_stream):
            error(400, "stream and AI path: letters, digits, '_' or '-' (no spaces)")
        cam = store.upsert_camera(f"cam_{stream}", _name(data), stream, ai_stream)
        return {"status": "ok", "camera": cam}

    @r.post("/rename_camera")
    def rename_camera(data=Depends(json_body)):
        if not data or "id" not in data or "name" not in data:
            error(400, "id and name required")
        cam = store.rename_camera(data["id"], _name(data))
        if cam is None:
            error(404, "Camera not found")
        return {"status": "ok", "camera": cam}

    @r.post("/remove_camera")
    def remove_camera(data=Depends(json_body)):
        if not data or "id" not in data:
            error(400, "id required")
        store.remove_camera(data["id"])
        with live.lock:
            live.counts.pop(data["id"], None)
        return {"status": "ok"}

    return r
