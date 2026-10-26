"""Finding this remote's edge server, so no IP address is ever baked into the remote.

Asks central: GET {central}/api/discover/remote?client=..&camera=..  (X-Device-Token)
  200 {"server_state": "running", "api_base": "http://<ip>:5000", "api_key": "..."}
      + "server" / "stream_key" when this remote sends the camera's video (control room:
        "Video from: MK15 remote"); see video.py
  200 {"server_state": "stopped"}      -> no server right now; the gimbal stays still
  403 / 404                            -> this remote is not (or no longer) authorised

Fault isolation: if central can't be reached, the last server that worked (cached on
disk) is used, so a central outage never stops a flight in progress. A refused token is
NOT overridden by the cache: a revoked remote must stop.
"""

import json
import logging
import os
import threading
from dataclasses import dataclass
from typing import Optional

import requests

log = logging.getLogger("discovery")


@dataclass(frozen=True)
class Ingest:
    """Where this remote sends the camera's video: as OBS is told (rtmp://<ip>:1935/ + key)."""
    server: str
    stream_key: str


@dataclass(frozen=True)
class Server:
    api_base: str
    api_key: str
    source: str                         # "central", "cache" or "static"
    video: Optional[Ingest] = None      # None: the laptop sends this camera's video (or nobody)


def _ingest(d):
    if d.get("server") and d.get("stream_key"):
        return Ingest(str(d["server"]), str(d["stream_key"]))
    return None


class Discovery:
    def __init__(self, cfg, http=None, timeout=5.0):
        self.cfg = cfg
        self.http = http or requests
        self.timeout = timeout

    def resolve(self) -> Optional[Server]:
        if self.cfg.static:
            video = Ingest(self.cfg.rtmp_server, self.cfg.stream_key) if self.cfg.rtmp_server else None
            return Server(self.cfg.api_base, self.cfg.api_key, "static", video)
        try:
            r = self.http.get(f"{self.cfg.central_url}/api/discover/remote",
                              params={"client": self.cfg.client, "camera": self.cfg.camera_id},
                              headers={"X-Device-Token": self.cfg.device_token}, timeout=self.timeout)
        except Exception as e:
            log.warning("Central unreachable (%s) - using the last known server", e)
            return self._cached()
        if r.status_code in (401, 403, 404):
            log.error("Central refused this remote (HTTP %s) - not controlling the gimbal", r.status_code)
            return None
        if r.status_code != 200:
            log.warning("Central error HTTP %s - using the last known server", r.status_code)
            return self._cached()
        d = r.json()
        if d.get("server_state") != "running" or not d.get("api_base"):
            log.info("Server for %s is %s - waiting", self.cfg.client, d.get("server_state", "unknown"))
            return None
        video = _ingest(d) if d.get("video_source") == "remote" else None
        server = Server(d["api_base"].rstrip("/"), d["api_key"], "central", video)
        self._save(server)
        return server

    def _cached(self) -> Optional[Server]:
        try:
            with open(self.cfg.cache_path) as f:
                d = json.load(f)
            return Server(d["api_base"], d["api_key"], "cache", _ingest(d))
        except Exception:
            return None

    def _save(self, server):
        try:
            os.makedirs(os.path.dirname(self.cfg.cache_path), exist_ok=True)
            tmp = f"{self.cfg.cache_path}.{threading.get_ident()}.tmp"   # gimbal and video ask separately
            d = {"api_base": server.api_base, "api_key": server.api_key}
            if server.video:
                d.update(server=server.video.server, stream_key=server.video.stream_key)
            with open(tmp, "w") as f:
                json.dump(d, f)
            os.replace(tmp, self.cfg.cache_path)          # atomic: never a half-written file
        except OSError as e:
            log.warning("Could not cache server address: %s", e)
