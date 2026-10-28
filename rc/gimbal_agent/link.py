"""The remote's connection to its edge server's control API, re-discovered when lost.

If the API stops answering for `rediscover_after_s` (e.g. the server was restarted and
got a new IP), ask discovery again, at most once every `rediscover_every_s`.
"""

import logging

import requests

log = logging.getLogger("link")

CLEAR = object()        # report_status(scene_max=CLEAR): send null, so the server forgets an old value


class EdgeApi:
    def __init__(self, server, camera_id, timeout=1.0):
        self.server = server
        self.camera_id = camera_id
        self.timeout = timeout
        self.session = requests.Session()               # reports (camera thread)
        self.session.headers["X-Api-Key"] = server.api_key
        self.poll_session = requests.Session()          # command polls (poller thread)
        self.poll_session.headers["X-Api-Key"] = server.api_key

    def poll_cmd(self, wait=0.0, applied=None):
        """Everything for this cycle, or None if the API didn't answer properly.
        wait: the server may hold the poll open that long for something new (older servers
        ignore it and answer at once). applied: (ts, server time) of the last command applied,
        for the control-delay readout."""
        params = {"camera_id": self.camera_id}
        if wait:
            params["wait"] = wait
        if applied:
            params["applied_ts"], params["applied_at"] = repr(float(applied[0])), repr(float(applied[1]))
        try:
            r = self.poll_session.get(f"{self.server.api_base}/get_gimbal_cmd", params=params,
                                      timeout=self.timeout + wait)
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None

    def _post(self, path, body):
        try:
            self.session.post(f"{self.server.api_base}/{path}",
                              json={"camera_id": self.camera_id, **body}, timeout=self.timeout)
        except Exception:
            pass

    def report_status(self, yaw=None, pitch=None, zoom=None, **extra):
        """Angle and zoom, plus what the camera is (model, zoom_max, thermal) and, on thermal
        cameras, the hottest/coldest temperature of the picture."""
        body = {k: v for k, v in (("yaw", yaw), ("pitch", pitch), ("zoom", zoom)) if v is not None}
        body.update({k: (None if v is CLEAR else v) for k, v in extra.items() if v is not None})
        self._post("report_gimbal_status", body)

    def report_temperature(self, result):
        """The answer to a "measure here" request from the portal (ok False: no answer)."""
        self._post("report_temperature", result)

    def report_preset_saved(self, preset_id, name, yaw, pitch):
        self._post("gimbal_save_preset", {"preset_id": preset_id, "name": name, "yaw": yaw, "pitch": pitch})


class ServerLink:
    def __init__(self, discovery, camera_id, api_factory=EdgeApi,
                 rediscover_after_s=5.0, rediscover_every_s=10.0):
        self.discovery = discovery
        self.camera_id = camera_id
        self.api_factory = api_factory
        self.rediscover_after_s = rediscover_after_s
        self.rediscover_every_s = rediscover_every_s
        self.api = None
        self.failing_since = None
        self.last_discovery = None

    def current(self, now):
        """The API to use right now, or None (no server known yet)."""
        if self.api is None and self._may_discover(now):
            self._discover(now)
        return self.api

    def report(self, ok, now):
        """Call after every poll. Repeated failures trigger re-discovery."""
        if ok:
            self.failing_since = None
            return
        if self.failing_since is None:
            self.failing_since = now
        if now - self.failing_since >= self.rediscover_after_s and self._may_discover(now):
            log.warning("API not answering for %.0fs - looking up the server again", now - self.failing_since)
            self._discover(now)

    def _may_discover(self, now):
        return self.last_discovery is None or now - self.last_discovery >= self.rediscover_every_s

    def _discover(self, now):
        self.last_discovery = now
        server = self.discovery.resolve()
        if server is None:
            self.api = None
            return
        if self.api is None or self.api.server != server:
            log.info("Using server %s (from %s)", server.api_base, server.source)
            self.api = self.api_factory(server, self.camera_id)
            self.failing_since = None
