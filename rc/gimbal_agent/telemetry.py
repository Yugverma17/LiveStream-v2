"""The drone's height (and position), read from its telemetry on the MK15, for measuring
objects in the picture.

The MK15 hands the drone's telemetry to apps on it over UDP (192.168.144.12:19856, the
"UDP" datalink QGroundControl uses). To be sent anything, an app has to say something first:
this sends one heartbeat a second and nothing else, ever (see mavlink.py for who it says it
is), and reads the position message.

It runs ONLY while the portal's measuring switch is on with "height from the drone" picked:
otherwise no socket is open and nothing is sent on the drone's link.

NOT YET TESTED ON A REAL MK15: whether the link serves this app and QGroundControl at the
same time is not known. First try on the ground, props off, QGroundControl open.
"""

import logging
import socket
import threading
import time

from . import mavlink

log = logging.getLogger("telemetry")

MK15_DATALINK = ("192.168.144.12", 19856)
HEARTBEAT_EVERY_S = 1.0
STALE_S = 3.0                   # a position older than this isn't used
QUIET_LOG_S = 10.0


def address(text):
    """("host", port) from "host:port"; the MK15's usual one when not given or malformed."""
    try:
        host, port = str(text).rsplit(":", 1)
        return (host, int(port)) if host else MK15_DATALINK
    except (TypeError, ValueError):
        return MK15_DATALINK


class DroneTelemetry:
    def __init__(self, addr=MK15_DATALINK, clock=time.time, make_socket=None):
        self.addr, self.clock = addr, clock
        self.make_socket = make_socket or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        self.wanted = False
        self._latest = None                 # (position, when)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def want(self, on):
        """Start or stop reading (the portal's switch). Stopped: nothing open, nothing sent."""
        on = bool(on)
        if on == self.wanted:
            return
        self.wanted = on
        if on:
            log.info("[DRONE] reading the drone's height from %s:%s", *self.addr)
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._loop, args=(self._stop,), name="drone-telemetry",
                                            daemon=True)
            self._thread.start()
        else:
            log.info("[DRONE] no longer reading the drone's telemetry")
            self._stop.set()
            with self._lock:
                self._latest = None

    def latest(self, now=None):
        """{"height", "lat", "lon", "heading"} if a position arrived lately, else None."""
        now = self.clock() if now is None else now
        with self._lock:
            if self._latest is None or now - self._latest[1] > STALE_S:
                return None
            return dict(self._latest[0])

    def _loop(self, stop):
        sock = None
        try:
            sock = self.make_socket()
            sock.settimeout(0.5)
            self.listen(sock, stop)
        except Exception:
            log.exception("[DRONE] telemetry reader stopped")
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def listen(self, sock, stop):
        parser, seq, last_beat, started = mavlink.Parser(), 0, None, self.clock()
        arriving, last_quiet_log = False, started
        while not stop.is_set():
            now = self.clock()
            if last_beat is None or now - last_beat >= HEARTBEAT_EVERY_S:
                last_beat = now
                try:
                    sock.sendto(mavlink.heartbeat(seq), self.addr)
                except OSError:
                    pass                    # link down: keep trying, once a second
                seq += 1
            try:
                data, _ = sock.recvfrom(2048)
            except (socket.timeout, OSError):
                data = b""
            for msgid, payload in parser.feed(data):
                if msgid != mavlink.GLOBAL_POSITION_INT:
                    continue
                pos = mavlink.position(payload)
                if pos is None:
                    continue
                with self._lock:
                    self._latest = (pos, self.clock())
                if not arriving:
                    arriving = True
                    log.info("[DRONE] telemetry arriving: height %.1f m", pos["height"])
            if self.latest() is None:
                now = self.clock()
                if arriving or now - last_quiet_log >= QUIET_LOG_S:
                    log.warning("[DRONE] no position from the drone (is its telemetry on the MK15's UDP link?)")
                    last_quiet_log = now
                arriving = False
