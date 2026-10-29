"""The physical SIYI gimbal, reached over UDP on the drone's local network.

One socket (one source port: a SIYI camera sends its replies to one place; with a second
socket for control, nearly every readout reply was lost and the camera looked "not
answering" every few seconds). Moving the camera still never waits for it:
  * speed, centre, angle and zoom are sent fire-and-forget (a lost speed packet is replaced
    0.1 s later); the zoom replies (they carry the zoom reached) are handled when they come;
  * readouts and the commands whose answer we log (focus, view switch) are request/reply, so
    "nothing happens" can be told apart from "the gimbal rejected it". Only the camera thread
    asks them (bridge.CameraWorker): each can take 0.3-2.4 s.
With start_receiver() one thread reads every reply and hands it to whoever waits for it;
without it (tests, one thread) a query reads the socket itself and poll_replies() picks up
the zoom replies without waiting.
"""

import logging
import socket
import threading
import time

from . import siyi

log = logging.getLogger("gimbal")

GIMBAL_ADDR = ("192.168.144.25", 37260)   # fixed for ZR10 / A8 mini / ZR30 via the MK15
LINK_PREFIX = "192.168.144."               # the MK15's own address on the drone link
SILENT_BEFORE_LINK = 3                     # queries in a row with no reply before trying the link
LINK_RETRY_S = 30.0
ACK_WAIT_S = 0.3                           # a zoom reply later than this: logged as "no answer"
SLIDER_ACK_WAIT_S = 3.0                    # the slider's: the camera may answer only once it got there


def bind_to_drone_link(sock, prefix=LINK_PREFIX):
    """Send the camera's traffic over the drone link instead of the MK15's internet.

    Android sends an app's traffic over its default network (Wi-Fi or mobile data) unless a
    socket is tied to another network. With Wi-Fi on, packets for the camera can leave
    through Wi-Fi and never arrive (seen on one MK15 while another worked). Tries:
      1. Android's ConnectivityManager: the network holding a 192.168.144.x address,
         network.bindSocket() on this socket;
      2. else a new socket sending FROM the MK15's 192.168.144.x address.
    Returns (socket to use, how) or (None, why not). Outside the Android app (Termux,
    tests) it does nothing.
    """
    try:
        from java import jclass               # Chaquopy: only inside the Agrocast Remote app
    except ImportError:
        return None, "not running inside the Android app"
    problems = []
    try:
        try:
            app = jclass("com.chaquo.python.Python").getPlatform().getApplication()
        except Exception:
            app = jclass("android.app.ActivityThread").currentApplication()
        cm = app.getSystemService("connectivity")
        for net in _items(cm.getAllNetworks()):
            lp = cm.getLinkProperties(net)
            if lp is None:
                continue
            addrs = [la.getAddress().getHostAddress() for la in _items(lp.getLinkAddresses())]
            if any(a.startswith(prefix) for a in addrs):
                pfd = jclass("android.os.ParcelFileDescriptor").fromFd(sock.fileno())
                try:
                    net.bindSocket(pfd.getFileDescriptor())     # the dup shares the socket
                finally:
                    pfd.close()
                return sock, f"Android network {lp.getInterfaceName()} ({', '.join(addrs)})"
    except Exception as e:
        problems.append(f"network binding: {e}")
    try:
        NI = jclass("java.net.NetworkInterface")
        for iface in _items(NI.getNetworkInterfaces()):
            for a in _items(iface.getInetAddresses()):
                ip = a.getHostAddress()
                if ip.startswith(prefix):
                    new = socket.socket(socket.AF_INET, sock.type)     # UDP (gimbal) or TCP (video)
                    new.bind((ip, 0))
                    return new, f"source address {ip} on {iface.getName()}"
    except Exception as e:
        problems.append(f"source address: {e}")
    if problems:
        return None, "failed: " + "; ".join(problems)
    return None, f"no {prefix}x address on this device (is the drone link up?)"


def _items(j):
    """A Java array, List or Enumeration as a Python list (Chaquopy can't iterate them all:
    "'Collections$UnmodifiableRandomAccessList' object is not iterable" on a real MK15)."""
    if j is None:
        return []
    if hasattr(j, "hasMoreElements"):
        out = []
        while j.hasMoreElements():
            out.append(j.nextElement())
        return out
    if hasattr(j, "toArray"):
        return list(j.toArray())
    return list(j)


class Gimbal:
    def __init__(self, addr=GIMBAL_ADDR, sock=None, verify_reply_crc=True, link_binder=bind_to_drone_link,
                 clock=time.time):
        self.addr = addr
        self.sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.05)
        self._lock = threading.RLock()      # state shared by the control loop and the camera thread
        self._pending = {}                  # cmd id -> (answer due by, on reply, on no reply): zoom acks
        self._waiting = {}                  # cmd id -> [event, reply]: queries waiting (receiver on)
        self._receiver = None
        self._receiver_stop = threading.Event()
        self.seq = siyi.Sequencer()
        self.verify_reply_crc = verify_reply_crc
        self.bad_replies = 0                # replies dropped for a bad CRC or shape
        self.link_binder, self.clock = link_binder, clock
        self.silent = 0                     # queries in a row the camera didn't answer
        self.ever_answered = False
        self.link_tried_at = None
        self.on_link = False                # traffic tied to the drone link (see bind_to_drone_link)
        self.detected = None                # (name, zoom_max, thermal) once the camera says what it is
        self.chosen = None                  # the same, for the camera picked in the portal (None = auto)
        self.known_zoom = None              # zoom the camera itself confirmed in a command reply
        self._bad_zoom_seen = None
        self.view = None                    # ZT6/ZT30 main picture last set: "thermal", "wide", "split" (None: not set)

    @property
    def reachable(self):
        """The camera answers our queries (False once a few in a row go unanswered)."""
        return self.silent < SILENT_BEFORE_LINK

    def _answered(self, ok):
        with self._lock:
            self._answered_locked(ok)

    def _answered_locked(self, ok):
        if ok:
            if not self.ever_answered or self.silent >= SILENT_BEFORE_LINK:
                log.info("[GIMBAL] camera answering%s", " (over the drone link)" if self.on_link else "")
            self.ever_answered, self.silent = True, 0
            return
        self.silent += 1
        if self.silent == SILENT_BEFORE_LINK:
            log.warning("[GIMBAL] camera not answering at %s:%s", *self.addr)
            self.detected = None            # it may come back as another camera (swapped on the drone)
            self.view = None                # and a restarted camera is back on its own default view
        now = self.clock()
        if (self.silent >= SILENT_BEFORE_LINK and not self.on_link and self.link_binder
                and (self.link_tried_at is None or now - self.link_tried_at >= LINK_RETRY_S)):
            self.link_tried_at = now
            sock, how = self.link_binder(self.sock)
            if sock is None:
                log.warning("[LINK] can't tie camera traffic to the drone link: %s", how)
                return
            if sock is not self.sock:
                old, self.sock = self.sock, sock
                self.sock.settimeout(0.05)
                try:
                    old.close()                     # (the receiver moves to the new one)
                except Exception:                   # only tidying up the old socket
                    pass
            self.on_link = True
            log.info("[LINK] camera traffic now goes over %s", how)

    # ---------------------------------------------------------------- receiver thread
    def start_receiver(self):
        """Read every reply on a thread of its own, so queries and commands share one socket
        and nothing but the asking thread ever waits."""
        if self._receiver is None:
            self._receiver_stop.clear()
            self._receiver = threading.Thread(target=self._receive_loop, name="gimbal-receive", daemon=True)
            self._receiver.start()
        return self

    def stop_receiver(self):
        if self._receiver is not None:
            self._receiver_stop.set()
            self._receiver.join(1.0)
            self._receiver = None

    def _receive_loop(self):
        while not self._receiver_stop.is_set():
            sock = self.sock
            try:
                raw, _ = sock.recvfrom(256)
            except socket.timeout:
                continue
            except OSError:                         # socket swapped for the drone link, or closed
                self._receiver_stop.wait(0.05)
                continue
            parsed = siyi.parse_packet(raw, self.verify_reply_crc)
            if parsed is None:
                self.bad_replies += 1
                continue
            try:
                self._dispatch(*parsed)
            except Exception:
                log.exception("[GIMBAL] handling a reply failed")

    def _dispatch(self, cmd_id, data):
        """A reply came: to the query waiting for it, else to the command expecting it."""
        with self._lock:
            waiter = self._waiting.get(cmd_id)
            entry = None if waiter else self._pending.pop(cmd_id, None)
        if waiter:
            waiter[1] = data
            waiter[0].set()
        elif entry:
            self._answered(True)            # as before: a zoom answer counts, its silence doesn't
            entry[1](data)

    # ---------------------------------------------------------------- transport
    def _packet(self, cmd_id, payload):
        with self._lock:
            seq = self.seq.next()
        return siyi.build_packet(cmd_id, payload, seq)

    def _send(self, cmd_id, payload):
        """No waiting."""
        try:
            self.sock.sendto(self._packet(cmd_id, payload), self.addr)
        except OSError as e:
            log.warning("Gimbal send error: %s", e)

    def _send_acked(self, cmd_id, payload, on_reply, on_silence, wait=ACK_WAIT_S):
        """No waiting: the reply (or its absence) is handled when it comes / by poll_replies()."""
        with self._lock:
            self._pending[cmd_id] = (self.clock() + wait, on_reply, on_silence)
        self._send(cmd_id, payload)

    def poll_replies(self, limit=32):
        """Called by the control loop every cycle, never waits. Without the receiver thread:
        read the replies already there. Either way: say when an expected one didn't come."""
        if self._receiver is None:
            got = []
            try:
                self.sock.settimeout(0)
                for _ in range(limit):
                    raw, _ = self.sock.recvfrom(256)
                    parsed = siyi.parse_packet(raw, self.verify_reply_crc)
                    if parsed is None:
                        self.bad_replies += 1
                    else:
                        got.append(parsed)
            except (socket.timeout, OSError):      # (BlockingIOError is an OSError): nothing more
                pass
            finally:
                self.sock.settimeout(0.05)
            for cmd_id, data in got:        # (speed acks and the like: nothing to do)
                self._dispatch(cmd_id, data)
        now = self.clock()
        with self._lock:
            late = [k for k, (due, _, _) in self._pending.items() if now > due]
            late = [self._pending.pop(k) for k in late]
        for _, _, on_silence in late:
            on_silence()

    def _query(self, cmd_id, payload=b"", timeout=0.3, readout=True):
        """Send and wait for the reply with the same command id; None on timeout. Only the
        camera thread asks (one query at a time).
        readout=False: a command that may simply not be acknowledged (focus on a camera
        without autofocus, zoom/view acks, temperatures on a camera without thermal): its
        silence says nothing about the camera."""
        if self._receiver is not None:
            return self._query_via_receiver(cmd_id, payload, timeout, readout)
        self.sock.settimeout(timeout)
        try:
            self.sock.sendto(self._packet(cmd_id, payload), self.addr)
            deadline = time.time() + timeout
            while time.time() < deadline:
                raw, _ = self.sock.recvfrom(256)
                parsed = siyi.parse_packet(raw, self.verify_reply_crc)
                if parsed is None:
                    self.bad_replies += 1
                    continue
                if parsed[0] == cmd_id:
                    self._answered(True)
                    return parsed[1]
                self._dispatch(*parsed)             # e.g. a zoom answer that came meanwhile
        except (socket.timeout, OSError):
            pass
        finally:
            self.sock.settimeout(0.05)
        if readout:
            self._answered(False)
        return None

    def _query_via_receiver(self, cmd_id, payload, timeout, readout):
        waiter = [threading.Event(), None]
        with self._lock:
            self._waiting[cmd_id] = waiter
        try:
            self._send(cmd_id, payload)
            got = waiter[0].wait(timeout)
        finally:
            with self._lock:
                self._waiting.pop(cmd_id, None)
        if got:
            self._answered(True)
            return waiter[1]
        if readout:
            self._answered(False)
        return None

    # ---------------------------------------------------------------- readouts
    def query_attitude(self):
        return siyi.decode_attitude(self._query(siyi.ACQUIRE_ATTITUDE))

    def query_zoom(self):
        return siyi.decode_zoom(self._query(siyi.CURRENT_ZOOM))

    def query_model(self):
        """The camera in use: the one picked in the portal, else what the camera says it is
        (asked once and remembered; None until it answers)."""
        if self.detected is None:
            m = siyi.decode_model(self._query(siyi.HARDWARE_ID))
            if m:
                self.detected = m
                log.info("[GIMBAL] camera says it is %s (zoom up to %sx%s)", m[0] or "an unknown model", m[1],
                         ", thermal" if m[2] else "")
        return self.model

    @property
    def model(self):
        return self.chosen or self.detected

    def choose_model(self, name):
        """The camera picked in the portal for this drone ("auto"/None: use what it reports)."""
        chosen = siyi.MODELS_BY_NAME.get(name) if name and name != "auto" else None
        if chosen != self.chosen:
            self.chosen = chosen
            log.info("[GIMBAL] camera chosen in the portal: %s", chosen[0] if chosen else "auto")

    @property
    def zoom_max(self):
        return self.model[1] if self.model else 30.0

    @property
    def thermal(self):
        return bool(self.model and self.model[2])

    # ---------------------------------------------------------------- thermal (ZT6 / ZT30)
    def measure_point(self, nx, ny):
        """Temperature (C) at a point of the thermal picture given as 0..1 of its width and
        height; None if the camera doesn't answer (or has no thermal camera)."""
        w, h = siyi.THERMAL_SIZE
        x = round(siyi.clamp(float(nx), 0.0, 1.0) * (w - 1))
        y = round(siyi.clamp(float(ny), 0.0, 1.0) * (h - 1))
        r = None
        for _ in range(2):                  # the camera can take a moment: wait longer, ask once more
            r = siyi.decode_temp_point(self._query(siyi.TEMP_AT_POINT, siyi.temp_point_payload(x, y, 1), timeout=1.2,
                                                   readout=False))
            if r:
                break
        log.info("[THERMAL] point (%s,%s): %s", x, y, f"{r['temp']:.1f} C" if r else "no answer")
        return r

    def query_scene_temps(self):
        """Hottest and coldest point of the whole thermal picture, or None."""
        return siyi.decode_temp_full(self._query(siyi.TEMP_FULL_IMAGE, siyi.temp_full_payload(1), timeout=0.6,
                                                 readout=False))

    def set_image_type(self, name):
        """Main picture: "thermal", "wide" or "split" (ZT6/ZT30)."""
        if name in siyi.IMAGE_TYPES:
            ack = self._query(siyi.SET_IMAGE_TYPE, siyi.image_type_payload(siyi.IMAGE_TYPES[name]), timeout=0.3,
                              readout=False)
            log.info("[GIMBAL] main picture -> %s (type %s): %s", name, siyi.IMAGE_TYPES[name],
                     f"camera answered {ack.hex()}" if ack is not None else "NO ANSWER")
            self.view = name                # (switches even when the camera sends no answer)

    # ---------------------------------------------------------------- commands
    def send_speed(self, yaw_speed, pitch_speed):
        self._send(siyi.GIMBAL_SPEED, siyi.speed_payload(yaw_speed, pitch_speed))

    def send_zoom(self, direction):
        """Zoom buttons. Never waits: the reply (it carries the zoom at that moment, so after
        "stop" where the zoom ended up) is read by poll_replies()."""
        direction = siyi.clamp(int(direction), -1, 1)

        def on_reply(data):
            ack = siyi.decode_zoom_ack(data)
            if ack is not None:
                self.known_zoom = ack
            if direction == 0:
                if ack is not None:
                    log.info("[ZOOM] stopped at %.1fx", ack)
            elif ack is None:
                on_silence()
            else:
                log.info("[ZOOM] cmd=%+d ACK zoom_multiple=%.1fx", direction, ack)

        def on_silence():
            if direction:
                log.info("[ZOOM] cmd=%+d NO ACK from gimbal (not reaching it, or firmware doesn't ack 0x05)",
                         direction)
        self._send_acked(siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(direction), on_reply, on_silence)

    def send_center(self):
        self._send(siyi.CENTER, siyi.center_payload())

    def send_focus(self, touch_x, touch_y):
        resp = self._query(siyi.AUTO_FOCUS, siyi.focus_payload(touch_x, touch_y), timeout=0.3, readout=False)
        if resp:
            ok = resp[0] == 1
            log.info("[FOCUS] touch=(%s,%s) ACK sta=%s (%s)", touch_x, touch_y, resp[0],
                     "SUCCESS" if ok else "ERROR - gimbal rejected it")
        else:
            log.info("[FOCUS] touch=(%s,%s) NO ACK from gimbal", touch_x, touch_y)

    def send_set_attitude(self, yaw_deg, pitch_deg):
        self._send(siyi.SET_ATTITUDE, siyi.attitude_payload(yaw_deg, pitch_deg))

    def send_absolute_zoom(self, level):
        """Zoom slider. Never waits: the reply is read by poll_replies()."""
        # never above what this camera can do: a ZT6 (6x digital) ignores a request for 10x
        level = min(float(level), self.zoom_max)

        def on_reply(ack):
            self.known_zoom = level
            log.info("[ZOOM] slider %.1fx: camera answered %s", level, ack.hex())
        self._send_acked(siyi.ABSOLUTE_ZOOM, siyi.absolute_zoom_payload(level), on_reply,
                         lambda: log.info("[ZOOM] slider %.1fx: NO ANSWER in %.0f s", level, SLIDER_ACK_WAIT_S),
                         wait=SLIDER_ACK_WAIT_S)

    def read_zoom(self):
        """The current zoom for the readout. A ZT6 answers the "current zoom" request (0x18)
        with numbers far above its 6x (15.4x while really at 3.5x), so a value above the
        camera's maximum is ignored (its raw bytes logged once) and the zoom the camera
        confirmed in its last zoom reply is used instead."""
        raw = self._query(siyi.CURRENT_ZOOM)
        z = siyi.decode_zoom(raw)
        if z is not None and 1.0 <= z <= self.zoom_max + 0.05:
            self.known_zoom = z
            return z
        if z is not None and raw != self._bad_zoom_seen:
            self._bad_zoom_seen = raw
            log.info("[ZOOM] camera's current-zoom reading %.1fx (raw %s) is outside 1-%.0fx: ignored, showing %s",
                     z, raw.hex(), self.zoom_max,
                     f"{self.known_zoom:.1f}x from its last zoom reply" if self.known_zoom else "nothing yet")
        return self.known_zoom

    def stop(self):
        """Stop moving and stop zooming."""
        self.send_speed(0, 0)
        self.send_zoom(0)
