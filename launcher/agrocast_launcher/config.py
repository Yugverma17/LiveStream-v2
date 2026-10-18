"""Where the launcher's settings come from, in this order:

  1. built into the .exe itself: the portal's "Download drone PC setup" appends this
     drone's settings to the end of the file, so the client gets ONE file to double-click;
  2. agrocast-launcher.json next to the program (from the control room);
  3. %APPDATA%\\Agrocast\\agrocast-launcher.json

    {"central_url": "https://livestreamxk.com", "client": "acme",
     "camera_id": "cam_drone", "device_token": "agd_...", "camera_name": "Drone 1"}

No server IP and no stream key in it: those are asked from central at every start.
"""

import json
import os
import sys
from dataclasses import dataclass

FILE_NAME = "agrocast-launcher.json"
MARKER = b"AGROCAST-CONFIG:"
TAIL_BYTES = 64 * 1024


@dataclass(frozen=True)
class LauncherConfig:
    central_url: str
    client: str
    camera_id: str
    device_token: str
    camera_name: str = ""
    client_name: str = ""

    @property
    def title(self):
        return f"{self.client_name or self.client} - {self.camera_name or self.camera_id}"


def app_dir():
    """Folder of the .exe (or of this package when run from source)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def from_dict(d, where):
    missing = [k for k in ("central_url", "client", "camera_id", "device_token") if not d.get(k)]
    if missing:
        raise ValueError(f"{where} is missing {', '.join(missing)}")
    return LauncherConfig(d["central_url"].rstrip("/"), d["client"], d["camera_id"], d["device_token"],
                          d.get("camera_name", ""), d.get("client_name", ""))


def embedded(path=None):
    """Settings appended to the end of the program file, or None."""
    path = path or (sys.executable if getattr(sys, "frozen", False) else None)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            tail = f.read()
    except OSError:
        return None
    i = tail.rfind(MARKER)
    if i < 0:
        return None
    return from_dict(json.loads(tail[i + len(MARKER):].decode("utf-8")), "the setup file")


def find_config(folder=None):
    candidates = [os.path.join(folder or app_dir(), FILE_NAME),
                  os.path.join(os.environ.get("APPDATA", ""), "Agrocast", FILE_NAME)]
    return next((p for p in candidates if os.path.isfile(p)), None)


def load(path):
    with open(path, encoding="utf-8") as f:
        return from_dict(json.load(f), os.path.basename(path))


def find(folder=None, exe_path=None):
    """(LauncherConfig, where it came from) or (None, None)."""
    cfg = embedded(exe_path)
    if cfg:
        return cfg, "embedded"
    path = find_config(folder)
    return (load(path), path) if path else (None, None)
