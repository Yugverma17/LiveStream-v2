"""Asking the SIYI camera how it encodes its video, and switching it to H.264.

Browsers can't play H.265 and RTMP can't carry it, and some cameras (the ZT6) have no codec
setting in the SIYI app. The SIYI SDK has two commands for it, over the same UDP port as
the gimbal (a socket of its own, so it never takes the gimbal loop's replies):

  0x20 request codec specs:  data = stream type
       reply: stream type, encoding (1 H.264, 2 H.265), width u16, height u16,
              bitrate u16 (kbps), frame rate u8
  0x21 send codec specs:     data = stream type, encoding, width u16, height u16, bitrate u16, 0
       reply: stream type, ok (1)

Stream types: 0 recording, 1 main stream (what RTSP main.264 / video1 carries), 2 sub stream.
"""

import logging
import socket
import struct

from . import siyi
from .gimbal import GIMBAL_ADDR, bind_to_drone_link

log = logging.getLogger("codec")

REQUEST_CODEC, SEND_CODEC = 0x20, 0x21
MAIN_STREAM = 1
H264, H265 = 1, 2
NAMES = {H264: "H.264", H265: "H.265"}


class CameraCodec:
    def __init__(self, addr=GIMBAL_ADDR, sock_factory=None, link_binder=bind_to_drone_link):
        self.addr = addr
        self.sock_factory = sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        self.link_binder = link_binder
        self.seq = siyi.Sequencer()

    def _ask(self, sock, cmd_id, data, timeout=0.6, tries=3):
        sock.settimeout(timeout)
        for _ in range(tries):
            try:
                sock.sendto(siyi.build_packet(cmd_id, data, self.seq.next()), self.addr)
                while True:
                    raw, _ = sock.recvfrom(256)
                    parsed = siyi.parse_packet(raw)
                    if parsed and parsed[0] == cmd_id:
                        return parsed[1]
            except (socket.timeout, OSError):
                continue
        return None

    def _request(self, cmd_id, data):
        """Directly first, then tied to the drone link (as the gimbal does when Wi-Fi is on)."""
        sock = self.sock_factory()
        try:
            reply = self._ask(sock, cmd_id, data)
            if reply is None and self.link_binder:
                bound, how = self.link_binder(sock)
                if bound is not None:
                    if bound is not sock:
                        sock.close()
                        sock = bound
                    reply = self._ask(sock, cmd_id, data)
            return reply
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def query(self, stream=MAIN_STREAM):
        """{"encoding", "width", "height", "kbps", "fps"} or None if the camera doesn't answer."""
        d = self._request(REQUEST_CODEC, bytes([stream]))
        if not d or len(d) < 8:
            return None
        enc, w, h, kbps = d[1], *struct.unpack("<HHH", d[2:8])
        return {"encoding": enc, "codec": NAMES.get(enc, f"type {enc}"), "width": w, "height": h,
                "kbps": kbps, "fps": d[8] if len(d) > 8 else None}

    def set_h264(self, width, height, kbps, stream=MAIN_STREAM):
        """True if the camera confirmed, False if it refused, None if it didn't answer."""
        d = self._request(SEND_CODEC, bytes([stream, H264]) + struct.pack("<HHH", width, height, kbps) + b"\x00")
        if not d or len(d) < 2:
            return None
        return d[1] == 1


def switch_to_h264(codec, max_kbps=3000):
    """Ask the camera's main stream to send H.264 (same picture size, at most max_kbps).
    Returns a short sentence for the log and the MK15 screen."""
    spec = codec.query()
    if spec is None:
        return "the camera didn't answer the codec question"
    log.info("[CODEC] main stream now: %s %dx%d %d kbps %s fps", spec["codec"], spec["width"], spec["height"],
             spec["kbps"], spec["fps"])
    if spec["encoding"] == H264:
        return "the camera already sends H.264"
    w, h = (spec["width"], spec["height"]) if spec["width"] and spec["height"] else (1280, 720)
    kbps = min(spec["kbps"] or max_kbps, max_kbps)
    ok = codec.set_h264(w, h, kbps)
    if ok:
        log.info("[CODEC] camera switched its main stream to H.264 %dx%d %d kbps", w, h, kbps)
        return "switched the camera to H.264"
    log.warning("[CODEC] camera %s the switch to H.264", "refused" if ok is False else "did not answer")
    return "the camera refused to switch to H.264" if ok is False else "the camera didn't answer the switch"
