"""Asks mediamtx's own HTTP API whether video is arriving on a stream.

mediamtx's API must be enabled (`api: yes`, which edge/boot does). Any failure means
"unknown", never an exception: status lights must not break the API.
"""

import time

import requests


class MediamtxProbe:
    def __init__(self, base_url, cache_s=2.0, timeout=0.5):
        self.base = base_url.rstrip("/")
        self.cache_s, self.timeout = cache_s, timeout
        self._cache = (0.0, None)

    def paths(self):
        """{stream_name: {"ready": bool, "readers": int}} or None if mediamtx can't be asked."""
        ts, data = self._cache
        if time.time() - ts < self.cache_s:
            return data
        try:
            r = requests.get(f"{self.base}/v3/paths/list", timeout=self.timeout)
            items = r.json().get("items", []) if r.status_code == 200 else None
            data = None if items is None else {
                p.get("name"): {"ready": bool(p.get("ready")), "readers": len(p.get("readers") or [])}
                for p in items
            }
        except Exception:
            data = None
        self._cache = (time.time(), data)
        return data
