"""The remote's settings file, ~/.agrocast/agent.json, written once by the installer.

Normal (discovery) mode, nothing about the server is stored:
    {"central_url": "https://livestreamxk.com", "client": "acme",
     "camera_id": "cam_drone", "device_token": "..."}

Static mode (no central yet, or for bench testing): add "api_base" and "api_key", and to
send the camera's video also "rtmp_server" (rtmp://<ip>:1935/) and "stream_key".

Optional: "camera_rtsp" when the camera's video is not at one of the usual SIYI addresses
(see video.py); "drone_telemetry" ("host:port") when the drone's telemetry is not at the
MK15's usual UDP address (see telemetry.py).
"""

import json
import os
from dataclasses import dataclass
from typing import Optional

DEFAULT_DIR = os.path.expanduser("~/.agrocast")


@dataclass(frozen=True)
class AgentConfig:
    camera_id: str = "cam_drone"
    central_url: Optional[str] = None
    client: Optional[str] = None
    device_token: Optional[str] = None
    api_base: Optional[str] = None      # static mode
    api_key: Optional[str] = None       # static mode
    rtmp_server: Optional[str] = None   # static mode, video
    stream_key: Optional[str] = None    # static mode, video
    camera_rtsp: Optional[str] = None
    drone_telemetry: Optional[str] = None
    state_dir: str = DEFAULT_DIR

    @property
    def static(self) -> bool:
        return bool(self.api_base and self.api_key)

    @property
    def cache_path(self) -> str:
        return os.path.join(self.state_dir, "last_server.json")


def load(path=None) -> AgentConfig:
    path = path or os.environ.get("AGROCAST_AGENT_CONFIG", os.path.join(DEFAULT_DIR, "agent.json"))
    with open(path) as f:
        d = json.load(f)
    cfg = AgentConfig(
        camera_id=d.get("camera_id", "cam_drone"),
        central_url=(d.get("central_url") or "").rstrip("/") or None,
        client=d.get("client"),
        device_token=d.get("device_token"),
        api_base=(d.get("api_base") or "").rstrip("/") or None,
        api_key=d.get("api_key"),
        rtmp_server=d.get("rtmp_server") or None,
        stream_key=d.get("stream_key") or None,
        camera_rtsp=d.get("camera_rtsp") or None,
        drone_telemetry=d.get("drone_telemetry") or None,
        state_dir=os.path.dirname(os.path.abspath(path)),
    )
    if not cfg.static and not (cfg.central_url and cfg.client and cfg.device_token):
        raise SystemExit(f"{path}: needs central_url + client + device_token (or api_base + api_key)")
    return cfg
