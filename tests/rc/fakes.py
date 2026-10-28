import socket

from rc.gimbal_agent import siyi
from rc.gimbal_agent.discovery import Server


class FakeSocket:
    """Records every packet sent; replies come from a queue (or time out)."""

    def __init__(self, replies=None):
        self.sent = []
        self.replies = list(replies or [])
        self.timeout = None

    def settimeout(self, t):
        self.timeout = t

    def sendto(self, data, addr):
        self.sent.append((siyi.parse_packet(data), addr))

    def recvfrom(self, n):
        if not self.replies:
            raise socket.timeout()
        return self.replies.pop(0), ("192.168.144.25", 37260)


class FakeGimbal:
    def __init__(self, attitude=None, zoom=None, model=None, temp=None, scene=None):
        self.calls = []
        self.attitude = attitude
        self.zoom = zoom
        self.model = model                  # (name, zoom_max, thermal) or None
        self.temp, self.scene = temp, scene

    def query_model(self):
        self.calls.append(("query_model",))
        return self.model

    def measure_point(self, nx, ny):
        self.calls.append(("measure_point", nx, ny))
        return None if self.temp is None else {"temp": self.temp, "x": 1, "y": 2}

    def query_scene_temps(self):
        self.calls.append(("query_scene_temps",))
        return self.scene

    def set_image_type(self, name):
        self.calls.append(("set_image_type", name))

    def __getattr__(self, name):
        if name.startswith("send_") or name == "stop":
            return lambda *a: self.calls.append((name, *a))
        raise AttributeError(name)

    def query_attitude(self):
        self.calls.append(("query_attitude",))
        return self.attitude

    def query_zoom(self):
        self.calls.append(("query_zoom",))
        return self.zoom

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


class FakeApi:
    def __init__(self, cmds=None, server=None):
        self.cmds = list(cmds or [])
        self.server = server or Server("http://1.2.3.4:5000", "k", "static")
        self.status = []
        self.presets = []
        self.polls = []                     # (wait, applied) of each poll

    def poll_cmd(self, wait=0.0, applied=None):
        self.polls.append((wait, applied))
        if not self.cmds:
            return None
        c = self.cmds.pop(0)
        if isinstance(c, Exception):
            raise c
        return c

    def report_status(self, **kw):
        self.status.append(kw)

    def report_temperature(self, result):
        self.temps = getattr(self, "temps", []) + [result]

    def report_preset_saved(self, *a):
        self.presets.append(a)


class FakeLink:
    def __init__(self, api):
        self.api = api
        self.reports = []

    def current(self, now):
        return self.api

    def report(self, ok, now):
        self.reports.append(ok)


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}

    def json(self):
        return self._body


class FakeHttp:
    """Stands in for `requests`: each get() returns (or raises) the next queued item."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r
