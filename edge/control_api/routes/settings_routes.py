"""Detection settings per camera: classes, confidence, model, overlay, follow speed/switch.
Written by the website, read by the AI worker every 2 s."""

from fastapi import APIRouter, Depends

from ...yolo_models import ALLOWED_MODELS, is_allowed
from ..deps import DEFAULT_CAM, cam_of, error, json_body
from ..store import DEFAULT_CLASSES

# what the portal may pick for a drone's camera ("auto": use what the camera reports)
CAMERA_MODELS = ("auto", "ZR10", "ZR30", "ZT6", "ZT30", "A8 mini", "A2 mini")


def build(store):
    r = APIRouter()

    @r.get("/get_classes")
    def get_classes(camera_id: str = DEFAULT_CAM):
        cfg = store.config(camera_id) or {}
        return cfg.get("classes", dict(DEFAULT_CLASSES))

    @r.post("/set_classes")
    def set_classes(data=Depends(json_body)):
        if not data or "classes" not in data:
            error(400, "Invalid request")
        store.update_config(cam_of(data), {"classes": data["classes"]})
        return {"status": "ok"}

    @r.get("/get_config")
    def get_config(camera_id: str = DEFAULT_CAM):
        cfg = store.config(camera_id)
        if cfg is None:
            return {"conf": 0.25, "model": "yolov8s.pt", "classes": dict(DEFAULT_CLASSES),
                    "follow_enabled": True}
        return cfg

    @r.post("/set_config")
    def set_config(data=Depends(json_body)):
        if not data:
            error(400, "Invalid request")
        changes = {}
        if "conf" in data:
            changes["conf"] = float(data["conf"])
        if "model" in data:
            if not is_allowed(data["model"]):
                error(400, f"model must be one of {', '.join(ALLOWED_MODELS)}")
            changes["model"] = data["model"]
        if "classes" in data:
            changes["classes"] = data["classes"]
        if "follow_speed" in data:       # clamped for safety: never reaches the worker wild
            changes["follow_speed"] = max(2.0, min(60.0, float(data["follow_speed"])))
        if "follow_enabled" in data:     # hard on/off, also enforced in the worker
            changes["follow_enabled"] = bool(data["follow_enabled"])
        if "camera_model" in data:       # the camera on this drone, picked in the portal
            if data["camera_model"] not in CAMERA_MODELS:
                error(400, f"camera_model must be one of {', '.join(CAMERA_MODELS)}")
            changes["camera_model"] = data["camera_model"]
        cfg = store.update_config(cam_of(data), changes)
        return {"status": "ok", "config": cfg}

    @r.get("/get_all_configs")
    def get_all_configs():
        return store.all_configs()

    @r.post("/set_overlay")
    def set_overlay(data=Depends(json_body)):
        if not data:
            error(400, "Invalid")
        cfg = store.update_config(cam_of(data), {"overlay": data.get("overlay", True)})
        return {"status": "ok", "overlay": cfg["overlay"]}

    return r
