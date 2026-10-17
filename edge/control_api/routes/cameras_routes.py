"""The cameras on this server."""

from fastapi import APIRouter, Depends

from ..deps import error, json_body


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
        stream = data["stream"]
        cam = store.upsert_camera(f"cam_{stream}", data["name"], stream,
                                  data.get("ai_stream", stream + "_ai"))
        return {"status": "ok", "camera": cam}

    @r.post("/rename_camera")
    def rename_camera(data=Depends(json_body)):
        if not data or "id" not in data or "name" not in data:
            error(400, "id and name required")
        cam = store.rename_camera(data["id"], data["name"])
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
