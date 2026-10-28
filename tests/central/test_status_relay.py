"""The portal's relay to an edge never waits for AWS (gimbal commands go through it)."""

import threading
import time

from central.cloud import CloudError, Instance
from central.status import StatusService

SERVER = {"id": 1, "instance_id": "i-1", "client_id": "acme", "instance_type": "t3.medium",
          "last_state": "running", "last_ip": "1.1.1.1"}


class Fleet:
    """describe() answers as told, and can be made to hang like a slow AWS call."""

    def __init__(self):
        self.state, self.ip, self.calls, self.forgotten = "running", "1.1.1.1", 0, []
        self.release = threading.Event()
        self.release.set()
        self.down = False

    def describe(self, ids):
        self.calls += 1
        self.release.wait(5)
        if self.down:
            raise CloudError("AWS unreachable")
        return {i: Instance(i, self.state, self.ip if self.state == "running" else None, "t3.medium") for i in ids}

    def forget(self, instance_id):
        self.forgotten.append(instance_id)


class Registry:
    def record_seen(self, *a):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def service():
    fleet, clock = Fleet(), Clock()
    return StatusService(Registry(), fleet, secrets=None, edge=None, clock=clock), fleet, clock


def until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_only_the_first_relay_asks_aws_then_the_known_ip_is_used():
    st, fleet, clock = service()
    assert st.relay_view(SERVER)["ip"] == "1.1.1.1" and fleet.calls == 1
    clock.t += 4
    assert st.relay_view(SERVER)["ip"] == "1.1.1.1" and fleet.calls == 1


def test_an_old_view_is_refreshed_in_the_background_without_waiting():
    st, fleet, clock = service()
    st.relay_view(SERVER)
    fleet.release.clear()                            # AWS now takes "forever"
    fleet.ip = "2.2.2.2"
    clock.t += 6
    start = time.time()
    assert st.relay_view(SERVER)["ip"] == "1.1.1.1"   # answered from what was known
    assert st.relay_view(SERVER)["ip"] == "1.1.1.1"
    assert time.time() - start < 0.2
    assert until(lambda: fleet.calls == 2)          # one lookup in the background, not one per request
    fleet.release.set()
    assert until(lambda: st.relay_view(SERVER)["ip"] == "2.2.2.2")
    assert fleet.calls == 2


def test_a_failed_relay_looks_the_server_up_again_at_once():
    st, fleet, clock = service()
    st.relay_view(SERVER)
    fleet.ip = "3.3.3.3"                              # restarted with a new IP
    st.relay_failed(SERVER)
    assert fleet.forgotten == ["i-1"]
    assert until(lambda: st.relay_view(SERVER)["ip"] == "3.3.3.3")


def test_a_stopped_server_is_looked_up_here_once_its_view_is_old():
    st, fleet, clock = service()
    fleet.state = "stopped"
    assert st.relay_view(SERVER)["state"] == "stopped"
    fleet.state = "running"
    clock.t += 1
    assert st.relay_view(SERVER)["state"] == "stopped"      # still fresh
    clock.t += 5
    assert st.relay_view(SERVER) == {"state": "running", "ip": "1.1.1.1", "instance_type": "t3.medium",
                                     "stale": False}


def test_aws_down_keeps_the_last_known_view_marked_stale():
    st, fleet, clock = service()
    fleet.down = True
    v = st.relay_view(SERVER)
    assert v["stale"] is True and v["ip"] == "1.1.1.1" and v["state"] == "running"
