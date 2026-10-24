"""Sends this remote's own log lines to central, so what happens on the MK15 (camera not
answering, zoom ignored, no temperature reading, view switch) can be read in the control
room instead of only on the device.

Lines are kept in memory; every few seconds the new ones go to central with the device's
own token. Its own thread and short timeouts, so it never slows gimbal control; if central
can't be reached the lines wait for the next try (the oldest are dropped past a limit).
"""

import collections
import logging
import threading

import requests

KEEP = 300                 # lines waiting to be sent, at most
SEND_EVERY_S = 5.0
MAX_PER_POST = 200
MAX_LINE = 400
QUIET = ("urllib3", "requests")   # their own retries/warnings would only echo our posts


class RemoteLog(logging.Handler):
    def __init__(self, cfg, http=None):
        super().__init__(logging.INFO)
        self.cfg, self.http = cfg, http or requests
        self.pending = collections.deque(maxlen=KEEP)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        self._stop = threading.Event()

    def emit(self, record):
        if record.name.startswith(QUIET):
            return
        try:
            self.pending.append(self.format(record)[:MAX_LINE])
        except Exception:
            pass

    def flush_once(self):
        """Send what's waiting; True if central took it."""
        cfg = self.cfg
        if not self.pending or not (cfg.central_url and cfg.device_token and cfg.client):
            return False
        batch = [self.pending.popleft() for _ in range(min(MAX_PER_POST, len(self.pending)))]
        try:
            r = self.http.post(f"{cfg.central_url}/api/agent/log",
                               json={"client": cfg.client, "camera": cfg.camera_id, "lines": batch},
                               headers={"X-Device-Token": cfg.device_token}, timeout=5)
            ok = r.status_code == 200
        except Exception:
            ok = False
        if not ok:
            self.pending.extendleft(reversed(batch))           # try again next time
        return ok

    def start(self):
        def loop():
            while not self._stop.wait(SEND_EVERY_S):
                self.flush_once()
        threading.Thread(target=loop, daemon=True, name="remote-log").start()

    def close(self):
        self._stop.set()
        self.flush_once()
        super().close()


def attach(cfg, http=None):
    """Start sending this process's log to central (nothing in static mode: no central)."""
    if cfg.static or not cfg.central_url:
        return None
    handler = RemoteLog(cfg, http)
    logging.getLogger().addHandler(handler)
    if logging.getLogger().level > logging.INFO or logging.getLogger().level == logging.NOTSET:
        logging.getLogger().setLevel(logging.INFO)
    handler.start()
    return handler


def detach(handler):
    if handler is not None:
        logging.getLogger().removeHandler(handler)
        handler.close()
