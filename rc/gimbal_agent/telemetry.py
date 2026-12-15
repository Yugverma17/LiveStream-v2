"""The drone's height (and position), read from its telemetry on the MK15, for measuring
objects in the picture.

The MK15 hands the drone's telemetry to apps on it over UDP (192.168.144.12:19856, the
"UDP" datalink QGroundControl uses). To be sent anything, an app has to say something first:
this sends one heartbeat a second and nothing else, ever (see mavlink.py for who it says it
is), and reads the position message.

It runs ONLY while the portal's measuring switch is on with "height from the drone" picked:
otherwise no socket is open and nothing is sent on the drone's link.

When no position comes, problem() says what does arrive (nothing at all / something that
isn't MAVLink / MAVLink without the position message): it goes to the portal and the log,
because on an MK15 that is the only way to tell a setting from a wiring fault. Seen on
Drone 2's MK15 (Nov 2026): SIYI's own FPV app showed the drone's height on its "Mavlink
OSD" while nothing arrived here; the FPV app does not need the UDP datalink, this does.

NOT YET TESTED ON A REAL MK15: whether the link serves this app and QGroundControl at the
same time is not known. First try on the ground, props off, QGroundControl open.

The other way in: Mission Planner on a laptop. Flying Drone 1 needs the MK15's Datalink on
Bluetooth to Mission Planner, and then nothing comes over UDP. The Agrocast add-on for Mission
Planner (rc/mission_planner/AgrocastDroneShare.cs, copied once into its plugins folder) sends
the drone's position and heartbeat packets to any MK15 that asks: while reading, this says
"AGROCAST-MK15" on the Wi-Fi (broadcast, UDP ASK_PORT) every ASK_EVERY_S and reads what comes
back on UDP MIRROR_PORT. Nothing to type anywhere; the laptop only has to be on the same Wi-Fi.
Mission Planner's own MAVLink Mirror (UDP Client to this MK15's address, port MIRROR_PORT) still
works too.
"""

import logging
import socket
import threading
import time

from . import mavlink

log = logging.getLogger("telemetry")

MK15_DATALINK = ("192.168.144.12", 19856)
MIRROR_PORT = 14555             # Mission Planner (the add-on, or its MAVLink Mirror) sends the copy here
ASK_PORT = 14556                # the add-on listens here for MK15s asking for the drone's data
ASK = b"AGROCAST-MK15 1"
ASK_EVERY_S = 2.0
HEARTBEAT_EVERY_S = 1.0
STALE_S = 3.0                   # a position older than this isn't used
QUIET_LOG_S = 10.0
PROBLEM_AFTER_S = 3.0           # this long without a position before saying why

NOTHING = ("nothing arrives on the MK15's data link. On the MK15: SIYI TX app > Datalink > "
           "Connection must be UDP")
MIRROR_HINT = ("Or, with the Datalink on Bluetooth to Mission Planner: the Agrocast add-on in Mission Planner, "
               "and the laptop on the same Wi-Fi as this MK15 ({host})")
NOT_MAVLINK = "data arrives on the MK15's data link, but it is not the drone's telemetry (MAVLink)"
NO_POSITION = "the drone's telemetry arrives, but without its position message"


def wifi_address():
    """This device's address on its internet network (the Wi-Fi the laptop should share), or
    None. Nothing is sent: a UDP "connect" only picks the way out."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        return None if ip.startswith(("0.", "127.", "192.168.144.")) else ip
    except OSError:
        return None
    finally:
        s.close()


def open_mirror_socket(port=MIRROR_PORT):
    """The socket Mission Planner's mirror sends to; None (logged) if the port can't be had."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)    # to ask the add-on on the laptop
        s.bind(("0.0.0.0", port))
        s.settimeout(0)
        return s
    except OSError as e:
        s.close()
        log.warning("[DRONE] can't listen for Mission Planner's mirror on UDP %s: %s", port, e)
        return None


def address(text):
    """("host", port) from "host:port"; the MK15's usual one when not given or malformed."""
    try:
        host, port = str(text).rsplit(":", 1)
        return (host, int(port)) if host else MK15_DATALINK
    except (TypeError, ValueError):
        return MK15_DATALINK


class DroneTelemetry:
    def __init__(self, addr=MK15_DATALINK, clock=time.time, make_socket=None, make_mirror=None,
                 wifi=wifi_address):
        self.addr, self.clock = addr, clock
        self.make_socket = make_socket or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        # a socket factory handed in (tests) opens no real mirror port unless one comes too
        self.make_mirror = make_mirror or (None if make_socket else open_mirror_socket)
        self.wifi = wifi
        self._wifi_host, self._wifi_at = None, None
        self.wanted = False
        self._latest = None                 # (position, when)
        self._problem = None                # why there is no position (text), once known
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
            log.info("[DRONE] reading the drone's height from %s:%s (and from Mission Planner on UDP %s)",
                     *self.addr, MIRROR_PORT)
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._loop, args=(self._stop,), name="drone-telemetry",
                                            daemon=True)
            self._thread.start()
        else:
            log.info("[DRONE] no longer reading the drone's telemetry")
            self._stop.set()
            with self._lock:
                self._latest = None
                self._problem = None

    def problem(self):
        """Why no position arrives, in words for the portal; None while one does, or while
        it is too early to say."""
        with self._lock:
            return self._problem

    def latest(self, now=None):
        """{"height", "lat", "lon", "heading"} if a position arrived lately, else None."""
        now = self.clock() if now is None else now
        with self._lock:
            if self._latest is None or now - self._latest[1] > STALE_S:
                return None
            return dict(self._latest[0])

    def _loop(self, stop):
        sock = mirror = None
        try:
            sock = self.make_socket()
            sock.settimeout(0.5)
            mirror = self.make_mirror() if self.make_mirror else None
            self.listen(sock, stop, mirror)
        except Exception:
            log.exception("[DRONE] telemetry reader stopped")
        finally:
            for s in (sock, mirror):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    @staticmethod
    def _drain(mirror, most=64):
        """What the mirror socket holds now (never waits)."""
        out = []
        for _ in range(most):
            try:
                data, _ = mirror.recvfrom(4096)
            except (BlockingIOError, socket.timeout, OSError):
                break
            out.append(data)
        return out

    def _nothing(self, mirror):
        """No data at all: the datalink setting, and the Mission Planner way when listening for it."""
        if mirror is None:
            return NOTHING
        now = self.clock()
        if self._wifi_at is None or now - self._wifi_at >= 30.0:      # looked up at most every 30 s
            try:
                self._wifi_host = self.wifi() if self.wifi else None
            except Exception:
                self._wifi_host = None
            self._wifi_at = now
        host = self._wifi_host
        return NOTHING + ". " + MIRROR_HINT.format(host=host or "address not known")

    def _ask(self, mirror):
        """Say on the Wi-Fi that this MK15 wants the drone's data (the add-on answers with it)."""
        host = self._wifi_host
        targets = [("255.255.255.255", ASK_PORT)]
        if host and host.count(".") == 3:
            targets.append((host.rsplit(".", 1)[0] + ".255", ASK_PORT))     # the hotspot's own broadcast (/24)
        for target in targets:
            try:
                mirror.sendto(ASK, target)
            except OSError:
                pass                        # no Wi-Fi now: keep asking

    def listen(self, sock, stop, mirror=None):
        parser, mparser = mavlink.Parser(), mavlink.Parser()      # one per stream (they interleave)
        seq, last_beat, last_ask, started = 0, None, None, self.clock()
        arriving, last_quiet_log = False, started
        got_bytes, since = 0, started       # what arrived since the last position (or the start)
        while not stop.is_set():
            now = self.clock()
            if last_beat is None or now - last_beat >= HEARTBEAT_EVERY_S:
                last_beat = now
                try:
                    sock.sendto(mavlink.heartbeat(seq), self.addr)
                except OSError:
                    pass                    # link down: keep trying, once a second
                seq += 1
            if mirror is not None and (last_ask is None or now - last_ask >= ASK_EVERY_S):
                last_ask = now
                if self._wifi_at is None or now - self._wifi_at >= 30.0:
                    self._nothing(mirror)      # (refreshes the Wi-Fi address it asks on)
                self._ask(mirror)
            try:
                data, _ = sock.recvfrom(2048)
            except (socket.timeout, OSError):
                data = b""
            chunks = [(parser, data, "the MK15's datalink")]
            if mirror is not None:
                chunks += [(mparser, d, "Mission Planner") for d in self._drain(mirror)]
            for p, chunk, source in chunks:
                got_bytes += len(chunk)
                for msgid, payload in p.feed(chunk):
                    if msgid != mavlink.GLOBAL_POSITION_INT:
                        continue
                    pos = mavlink.position(payload)
                    if pos is None:
                        continue
                    with self._lock:
                        self._latest = (pos, self.clock())
                        self._problem = None
                    got_bytes, since, parser.seen, mparser.seen = 0, self.clock(), {}, {}
                    if arriving != source:
                        arriving = source
                        log.info("[DRONE] telemetry arriving from %s: height %.1f m", source, pos["height"])
            if self.latest() is None:
                now = self.clock()
                if now - since >= PROBLEM_AFTER_S:
                    seen = {**parser.seen, **mparser.seen}
                    # a heartbeat (checksum checked) is in every MAVLink stream: without one it's something else
                    why = (self._nothing(mirror) if not got_bytes else NO_POSITION if mavlink.HEARTBEAT in seen
                           else NOT_MAVLINK)
                    with self._lock:
                        self._problem = why
                    if arriving or now - last_quiet_log >= QUIET_LOG_S:
                        log.warning("[DRONE] no position: %s (%d bytes, message ids %s, %d damaged)", why,
                                    got_bytes, sorted(seen) or "none", parser.damaged + mparser.damaged)
                        last_quiet_log = now
                    arriving = False
