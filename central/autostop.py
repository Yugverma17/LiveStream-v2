"""Stop a client's server after N minutes with nothing happening, so an AI server isn't
billed all night because someone forgot it. Off unless the admin sets minutes for that
client.

"Nothing happening" = the edge answers and reports no camera with video arriving and no
remote connected. If the edge can't be checked, the server is NEVER stopped: unknown is
not idle.
"""

import logging
import threading
import time

from .cloud import CloudError

log = logging.getLogger("autostop")


class AutoStop:
    def __init__(self, registry, status, fleet, clock=time.time):
        self.registry, self.status, self.fleet = registry, status, fleet
        self.clock = clock
        self.idle_since = {}                     # server id -> when it was first seen idle

    def tick(self):
        now = self.clock()
        stopped = []
        for client in self.registry.clients():
            minutes = client.get("auto_stop_minutes")
            servers = self.registry.servers(client["id"])
            if not minutes:
                for s in servers:
                    self.idle_since.pop(s["id"], None)
                continue
            try:
                views = self.status.server_views(servers)
            except CloudError:
                continue
            for s in servers:
                v = views[s["id"]]
                if v["state"] != "running" or not v["ip"] or v["stale"]:
                    self.idle_since.pop(s["id"], None)
                    continue
                edge = self.status.edge_health(s["id"], v["ip"], client["id"])
                busy = edge.get("reachable") is not True or any(
                    c.get("video_in") or c.get("remote_connected") for c in edge.get("cameras", []))
                if busy:
                    self.idle_since.pop(s["id"], None)
                    continue
                since = self.idle_since.setdefault(s["id"], now)
                if now - since >= minutes * 60:
                    try:
                        self.fleet.stop(s["instance_id"])
                    except CloudError as e:
                        log.warning("auto-stop of %s failed: %s", s["instance_id"], e)
                        continue
                    self.registry.log("auto-stop", "stop_server", client["id"],
                                      f"{s['instance_id']} idle {minutes} min")
                    self.idle_since.pop(s["id"], None)
                    stopped.append(s["id"])
        return stopped


class Ticker:
    """Calls fn() every `every_s` on a daemon thread; an exception never ends the loop."""

    def __init__(self, fn, every_s=60.0):
        self.fn, self.every_s = fn, every_s
        self._stop = threading.Event()

    def start(self):
        def loop():
            while not self._stop.wait(self.every_s):
                try:
                    self.fn()
                except Exception:
                    log.exception("background tick failed")
        threading.Thread(target=loop, daemon=True, name="ticker").start()

    def stop(self):
        self._stop.set()
