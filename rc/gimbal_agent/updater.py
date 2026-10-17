"""Notices when central publishes a new agent version.

It never swaps code inside the running process (risky). It only raises a flag; the main
loop then stops the gimbal and exits, and start-agent.sh downloads, verifies (SHA-256)
and starts the new version. Checked on its own thread so a slow check can never stall
gimbal control. Disabled in static mode (no central).
"""

import logging
import os
import threading
import time

import requests

log = logging.getLogger("updater")

CHECK_EVERY_S = 10


def installed_version():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return "dev"


class UpdateWatcher:
    def __init__(self, central_url, current=None, http=None, client=None):
        # ask for THIS client's version, the same one start-agent.sh installs
        query = f"?client={client}" if client else ""
        self.url = f"{central_url}/api/agent/manifest{query}" if central_url else None
        self.current = current or installed_version()
        self.http = http or requests
        self.update_available = threading.Event()

    def check_once(self):
        if not self.url:
            return False
        try:
            r = self.http.get(self.url, timeout=5)
            latest = r.json().get("version") if r.status_code == 200 else None
        except Exception:
            return False                       # network hiccup: try again next time
        if latest and latest != self.current:
            log.info("[UPDATE] version %s available (running %s) - will restart to apply", latest, self.current)
            self.update_available.set()
            return True
        return False

    def start(self):
        if not self.url:
            return

        def loop():
            while not self.update_available.is_set():
                time.sleep(CHECK_EVERY_S)
                self.check_once()

        threading.Thread(target=loop, daemon=True, name="update-watcher").start()
