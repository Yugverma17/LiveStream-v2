"""Ask central where to send the video right now (standard library only, small .exe)."""

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Answer:
    status: str                     # "running", "waiting", "standby", "refused", "unreachable"
    message: str
    server: Optional[str] = None    # rtmp://<ip>:1935/
    stream_key: Optional[str] = None


def ask(cfg, opener=urllib.request.urlopen, timeout=8):
    q = urllib.parse.urlencode({"client": cfg.client, "camera": cfg.camera_id})
    req = urllib.request.Request(f"{cfg.central_url}/api/discover/launcher?{q}",
                                 headers={"X-Device-Token": cfg.device_token, "User-Agent": "AgrocastLauncher"})
    try:
        with opener(req, timeout=timeout) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            return Answer("refused", "This laptop isn't authorised (code revoked or wrong). "
                                     "Ask Agrocast for a new agrocast-launcher.json.")
        return Answer("unreachable", f"Agrocast answered with an error ({e.code}). Retrying…")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return Answer("unreachable", f"Can't reach Agrocast ({getattr(e, 'reason', e)}). Retrying…")
    state = d.get("server_state")
    if state == "running" and d.get("server") and d.get("stream_key"):
        return Answer("running", f"Server online at {d['server']}", d["server"], d["stream_key"])
    if state == "video_from_remote":
        return Answer("standby", "This drone's video now comes from its MK15 remote, so this laptop "
                                 "doesn't stream. (Agrocast can switch it back to the laptop.)")
    if state == "not_configured":
        return Answer("waiting", "The server isn't set up yet. Ask Agrocast to finish setting it up.")
    return Answer("waiting", f"The video server is {state or 'off'}. Waiting for it to start "
                             "(ask Agrocast to start it)…")
