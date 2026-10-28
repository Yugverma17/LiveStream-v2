"""Every HTTP call the worker makes to the control API, in one place.

Each call has a short timeout and returns None (or False) on any failure instead of
raising, so an unreachable API can never crash or stall the worker.
"""

import logging

import requests

log = logging.getLogger("api")


class ControlApi:
    def __init__(self, base, api_key, camera_id, timeout=1.0):
        self.base = base
        self.camera_id = camera_id
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["X-Api-Key"] = api_key   # header, not URL: keeps keys out of logs

    def _get(self, path, **params):
        try:
            r = self.session.get(f"{self.base}/{path}",
                                 params={"camera_id": self.camera_id, **params}, timeout=self.timeout)
            return r.json() if r.status_code == 200 else None
        except Exception as e:
            log.debug("GET %s failed: %s", path, e)
            return None

    def _post(self, path, body, timeout=None):
        try:
            r = self.session.post(f"{self.base}/{path}", json={"camera_id": self.camera_id, **body},
                                  timeout=timeout or self.timeout)
            return r.status_code == 200
        except Exception as e:
            log.debug("POST %s failed: %s", path, e)
            return False

    # ---- settings and counts ----
    def get_config(self):
        return self._get("get_config")

    def take_reset_flag(self) -> bool:
        data = self._get("get_reset_flag")
        return bool(data and data.get("reset"))

    def set_counts(self, counts):
        return self._post("set_counts", {"counts": counts})

    def save_session(self, session):
        return self._post("save_session", session, timeout=3.0)

    # ---- auto-follow ----
    def get_follow_target(self):
        return self._get("get_follow_target")

    def get_gimbal_status(self):
        return self._get("get_gimbal_status")

    def set_follow_cmd(self, pan, tilt, active, track_id, state=None):
        body = {"pan": pan, "tilt": tilt, "active": active, "track_id": track_id}
        if state:
            body["state"] = state       # tracking / searching / holding / lost, for the portal
        return self._post("set_follow_cmd", body)

    def report_reacquire(self, track_id, class_id):
        return self._post("set_follow_target", {"track_id": track_id, "class_id": class_id})

    def push_detections(self, boxes, w, h):
        return self._post("push_detections", {"boxes": boxes, "w": w, "h": h})

    def heartbeat(self, info):
        return self._post("worker_heartbeat", info)
