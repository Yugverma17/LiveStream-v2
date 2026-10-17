"""Shared helpers for the route modules."""

from fastapi import HTTPException, Request

DEFAULT_CAM = "cam_drone"


async def json_body(request: Request):
    """The JSON object sent, or None if there was none or it wasn't an object
    (the original treated both as 'no data')."""
    try:
        data = await request.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def error(status, message):
    """Raise the same error shape the original API used: {"error": "..."}."""
    raise HTTPException(status_code=status, detail=message)


def cam_of(data):
    return (data or {}).get("camera_id", DEFAULT_CAM)


def clamp(v, lo, hi):
    try:
        v = float(v)
    except (TypeError, ValueError):
        v = 0
    return max(lo, min(hi, v))
