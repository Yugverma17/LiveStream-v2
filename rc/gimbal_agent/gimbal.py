"""The physical SIYI gimbal, reached over UDP on the drone's local network.

Fire-and-forget for motion (a lost speed packet is replaced 0.1 s later), request/reply
for readouts and for the commands whose ACK we log (zoom, focus) so "nothing happens"
can be told apart from "the gimbal rejected it".
"""

import logging
import socket
import time

from . import siyi

log = logging.getLogger("gimbal")

GIMBAL_ADDR = ("192.168.144.25", 37260)   # fixed for ZR10 / A8 mini / ZR30 via the MK15


class Gimbal:
    def __init__(self, addr=GIMBAL_ADDR, sock=None, verify_reply_crc=True):
        self.addr = addr
        self.sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.05)
        self.seq = siyi.Sequencer()
        self.verify_reply_crc = verify_reply_crc
        self.bad_replies = 0                # replies dropped for a bad CRC or shape

    # ---------------------------------------------------------------- transport
    def _packet(self, cmd_id, payload):
        return siyi.build_packet(cmd_id, payload, self.seq.next())

    def _send(self, cmd_id, payload):
        try:
            self.sock.sendto(self._packet(cmd_id, payload), self.addr)
        except OSError as e:
            log.warning("Gimbal send error: %s", e)

    def _query(self, cmd_id, payload=b"", timeout=0.3):
        """Send and wait for the reply with the same command id; None on timeout."""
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
                    return parsed[1]
        except (socket.timeout, OSError):
            pass
        finally:
            self.sock.settimeout(0.05)
        return None

    # ---------------------------------------------------------------- readouts
    def query_attitude(self):
        return siyi.decode_attitude(self._query(siyi.ACQUIRE_ATTITUDE))

    def query_zoom(self):
        return siyi.decode_zoom(self._query(siyi.CURRENT_ZOOM))

    # ---------------------------------------------------------------- commands
    def send_speed(self, yaw_speed, pitch_speed):
        self._send(siyi.GIMBAL_SPEED, siyi.speed_payload(yaw_speed, pitch_speed))

    def send_zoom(self, direction):
        direction = siyi.clamp(int(direction), -1, 1)
        if direction == 0:
            self._send(siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(0))
            return
        ack = siyi.decode_zoom_ack(self._query(siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(direction), timeout=0.08))
        if ack is None:
            log.info("[ZOOM] cmd=%+d NO ACK from gimbal (not reaching it, or firmware doesn't ack 0x05)", direction)
        else:
            log.info("[ZOOM] cmd=%+d ACK zoom_multiple=%.1fx", direction, ack)

    def send_center(self):
        self._send(siyi.CENTER, siyi.center_payload())

    def send_focus(self, touch_x, touch_y):
        resp = self._query(siyi.AUTO_FOCUS, siyi.focus_payload(touch_x, touch_y), timeout=0.3)
        if resp:
            ok = resp[0] == 1
            log.info("[FOCUS] touch=(%s,%s) ACK sta=%s (%s)", touch_x, touch_y, resp[0],
                     "SUCCESS" if ok else "ERROR - gimbal rejected it")
        else:
            log.info("[FOCUS] touch=(%s,%s) NO ACK from gimbal", touch_x, touch_y)

    def send_set_attitude(self, yaw_deg, pitch_deg):
        self._send(siyi.SET_ATTITUDE, siyi.attitude_payload(yaw_deg, pitch_deg))

    def send_absolute_zoom(self, level):
        self._send(siyi.ABSOLUTE_ZOOM, siyi.absolute_zoom_payload(level))

    def stop(self):
        """Stop moving and stop zooming."""
        self.send_speed(0, 0)
        self.send_zoom(0)
