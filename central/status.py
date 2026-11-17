"""Live status for the admin room and for discovery: each server's AWS state and current
IP, plus what the edge itself reports (video in, AI worker, remote connected).

Fault isolation:
  * AWS unreachable  -> the last state/IP seen is used, marked "stale": true;
  * one edge down    -> only its row shows unreachable; probes run in parallel, each
                        with its own timeout, so a dead server doesn't slow the page;
  * no API key yet   -> the edge isn't probed; everything else still shows.

The portal's relay to an edge (every gimbal command) never waits for AWS: relay_view() gives
the last state/IP seen and refreshes it in the background (at once when a relay couldn't
reach the edge: relay_failed()). describe_instances can take a second or more; it used to
run on the command path every time the 5 s cache ran out.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import sizing
from .cloud import CloudError

log = logging.getLogger("status")

RELAY_REFRESH_S = 5.0          # the relay's state/IP is looked up again (in the background) this often


class StatusService:
    def __init__(self, registry, fleet, secrets, edge, probe_cache_s=3.0, clock=time.time,
                 relay_refresh_s=RELAY_REFRESH_S):
        self.registry, self.fleet, self.secrets, self.edge = registry, fleet, secrets, edge
        self.probe_cache_s = probe_cache_s
        self.relay_refresh_s = relay_refresh_s
        self.clock = clock
        self._probes = {}                       # server id -> (ts, result)
        self._relay = {}                        # server id -> (ts, view) for the portal's relay
        self._refreshing = set()                # server ids with a background lookup running
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="edge-probe")

    # ---------------------------------------------------------------- AWS state
    def server_views(self, servers):
        """{server_id: {"state", "ip", "instance_type", "stale"}}."""
        if not servers:
            return {}
        try:
            live = self.fleet.describe([s["instance_id"] for s in servers])
        except CloudError as e:
            log.warning("AWS unreachable, showing last known state: %s", e)
            return {s["id"]: {"state": s["last_state"] or "unknown", "ip": s["last_ip"],
                              "instance_type": s["instance_type"], "stale": True} for s in servers}
        views = {}
        for s in servers:
            inst = live[s["instance_id"]]
            ip = inst.public_ip if inst.state == "running" else None
            if (inst.state, ip) != (s["last_state"], s["last_ip"]):
                self.registry.record_seen(s["instance_id"], inst.state, ip, inst.instance_type)
            views[s["id"]] = {"state": inst.state, "ip": ip,
                              "instance_type": inst.instance_type or s["instance_type"], "stale": False}
        return views

    def server_view(self, server):
        return self.server_views([server])[server["id"]]

    # ---------------------------------------------------------------- the portal's relay
    def relay_view(self, server):
        """server_view() for the relay, without waiting on AWS: the last view seen, looked up
        again in the background once older than relay_refresh_s. Asks AWS here only the first
        time, or when the server wasn't running (a stopped server has no commands to delay)."""
        now = self.clock()
        with self._lock:
            hit = self._relay.get(server["id"])
        if hit is None:
            return self._refresh_relay(server)
        old = now - hit[0] >= self.relay_refresh_s
        if old and (hit[1]["state"] != "running" or not hit[1]["ip"]):
            return self._refresh_relay(server)
        if old:
            self._refresh_relay_soon(server)
        return hit[1]

    def relay_failed(self, server):
        """The edge didn't answer at its known IP (stopped? new IP?): look again now, in the
        background, so the next request uses the right answer."""
        self.fleet.forget(server["instance_id"])
        self._refresh_relay_soon(server)

    def _refresh_relay(self, server):
        view = self.server_view(server)
        with self._lock:
            self._relay[server["id"]] = (self.clock(), view)
        return view

    def _refresh_relay_soon(self, server):
        with self._lock:
            if server["id"] in self._refreshing:
                return
            self._refreshing.add(server["id"])

        def job():
            try:
                self._refresh_relay(server)
            except Exception:
                log.exception("relay: looking up server %s failed", server["id"])
            finally:
                with self._lock:
                    self._refreshing.discard(server["id"])
        self._pool.submit(job)

    # ---------------------------------------------------------------- edge probes
    def edge_health(self, server_id, ip, client_id):
        now = self.clock()
        with self._lock:
            hit = self._probes.get(server_id)
            if hit and hit[0] == ip and now - hit[1] < self.probe_cache_s:
                return hit[2]
        try:
            key = self.secrets.api_key(client_id)
        except CloudError:
            key = None
        if not key:
            result = {"reachable": None, "reason": "no API key yet"}
        else:
            st = self.edge.status(ip, key)
            result = {"reachable": st is not None, **({"version": st.get("version"),
                                                       "mediamtx_reachable": st.get("mediamtx_reachable"),
                                                       "public_ip": st.get("public_ip"),
                                                       # True when the server's video config uses its
                                                       # current AWS IP (re-synced at every boot)
                                                       "ip_synced": st.get("public_ip") == ip if st.get("public_ip") else None,
                                                       "cameras": st.get("cameras", [])} if st else {})}
        with self._lock:
            self._probes[server_id] = (ip, now, result)
        return result

    # ---------------------------------------------------------------- overview
    def overview(self):
        servers = self.registry.servers()
        views = self.server_views(servers)
        jobs = {s["id"]: self._pool.submit(self.edge_health, s["id"], views[s["id"]]["ip"], s["client_id"])
                for s in servers if views[s["id"]]["state"] == "running" and views[s["id"]]["ip"]}
        edge = {}
        for sid, fut in jobs.items():
            try:
                edge[sid] = fut.result(timeout=5)
            except Exception as e:                 # one bad probe never breaks the page
                edge[sid] = {"reachable": False, "reason": str(e)}

        reserved = self.fleet.reservations() if servers else {}
        clients = []
        for c in self.registry.clients():
            mine = [s for s in servers if s["client_id"] == c["id"]]
            cams = self.registry.cameras(c["id"])
            # the plan's number, or the cameras it really has if that's more (records made
            # before add_camera kept the two in step)
            count = max(c["cameras"], len(cams))
            clients.append({
                **c,
                "camera_count": count,                        # "cameras" is the list
                "has_portal_password": bool(c["has_portal_password"]),
                "recommended": sizing.recommend(c["plan"], count),
                "servers": [{"id": s["id"], "instance_id": s["instance_id"], "role": s["role"],
                             "deployed_version": s["deployed_version"], "deployed_at": s["deployed_at"],
                             # the size it normally runs at, and the ones it may be switched to
                             "usual_type": s.get("usual_type") or views[s["id"]]["instance_type"],
                             "sizes": sizing.sizes_for(s["role"]),
                             "vcpus": {t: sizing.VCPUS.get(t) for t in sizing.sizes_for(s["role"])},
                             # how many of those vCPUs this AWS account may run at once (None: unknown)
                             "vcpu_limit": self.fleet.vcpu_limit(sizing.quota_code(
                                 s.get("usual_type") or views[s["id"]]["instance_type"])),
                             # AWS holds a machine for it (Start always works), or None
                             "reservation": reserved.get(s["instance_id"]),
                             **views[s["id"]], "edge": edge.get(s["id"])} for s in mine],
                "cameras": cams,
                "devices": self.registry.devices(c["id"]),
            })
        aws_ok = not any(v["stale"] for v in views.values())
        return {"time": self.clock(), "aws_reachable": aws_ok, "clients": clients}
