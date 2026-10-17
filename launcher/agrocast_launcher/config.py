"""agrocast-launcher.json: downloaded from the admin room, saved next to the launcher.

    {"central_url": "https://livestreamxk.com", "client": "acme",
     "camera_id": "cam_drone", "device_token": "agd_..."}

No server IP and no stream key in it: those are asked from central at every start.
"""

import json
import os
import sys
from dataclasses import dataclass

FILE_NAME = "agrocast-launcher.json"


@dataclass(frozen=True)
class LauncherConfig:
    central_url: str
    client: str
    camera_id: str
    device_token: str


def app_dir():
    """Folder of the .exe (or of this package when run from source)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_config(folder=None):
    candidates = [os.path.join(folder or app_dir(), FILE_NAME),
                  os.path.join(os.environ.get("APPDATA", ""), "Agrocast", FILE_NAME)]
    return next((p for p in candidates if os.path.isfile(p)), None)


def load(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    missing = [k for k in ("central_url", "client", "camera_id", "device_token") if not d.get(k)]
    if missing:
        raise ValueError(f"{os.path.basename(path)} is missing {', '.join(missing)}")
    return LauncherConfig(d["central_url"].rstrip("/"), d["client"], d["camera_id"], d["device_token"])
