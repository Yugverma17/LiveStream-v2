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
# what a mobile uplink keeps up with: at 3 Mbps bard Drone 2's MK15 skipped up to 420 of 900
# frames in 30 s (each skip freezes the picture until the next keyframe)
MOBILE_KBPS = 2000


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


def switch_to_h264(codec, max_kbps=MOBILE_KBPS, settle_s=6.0, sleep=None):
    """Ask the camera to send H.264 (same picture size, at most max_kbps) and check that it
    really did: the ZR10 answers OK to the main stream (1) and carries on with H.265, so
    then the recording (0) and sub (2) streams are tried too, since some cameras feed RTSP
    from one of those. Returns a short sentence for the log and the MK15 screen."""
    import time
    sleep = sleep or time.sleep
    specs = {}
    for stream in (MAIN_STREAM, 0, 2):
        spec = codec.query(stream)
        if spec is not None:
            specs[stream] = spec
            log.info("[CODEC] stream %d (%s) now: %s %dx%d %d kbps %s fps", stream,
                     {0: "recording", 1: "main", 2: "sub"}[stream], spec["codec"], spec["width"],
                     spec["height"], spec["kbps"], spec["fps"])
    if MAIN_STREAM not in specs:
        return "the camera didn't answer the codec question"
    if specs[MAIN_STREAM]["encoding"] == H264:
        return "the camera already sends H.264"
    answers = []
    for stream in (MAIN_STREAM, 0, 2):
        spec = specs.get(stream)
        if spec is None or spec["encoding"] == H264:
            continue
        w, h = (spec["width"], spec["height"]) if spec["width"] and spec["height"] else (1280, 720)
        kbps = min(spec["kbps"] or max_kbps, max_kbps)
        ok = codec.set_h264(w, h, kbps, stream=stream)
        answers.append(ok)
        log.info("[CODEC] stream %d -> H.264 %dx%d %d kbps: camera %s", stream, w, h, kbps,
                 {True: "said OK", False: "refused", None: "did not answer"}[ok])
        if stream == MAIN_STREAM and ok:
            waited = 0.0
            while waited < settle_s:                       # give the encoder a moment to restart
                sleep(1.0)
                waited += 1.0
                now = codec.query(MAIN_STREAM)
                if now and now["encoding"] == H264:
                    log.info("[CODEC] main stream is H.264 now")
                    return "switched the camera to H.264"
    now = codec.query(MAIN_STREAM)
    if now and now["encoding"] == H264:
        return "switched the camera to H.264"
    if True in answers:
        log.warning("[CODEC] the camera said OK but still sends %s", now["codec"] if now else "H.265")
        return ("the camera said OK but still sends H.265: set H.264 in the SIYI app, "
                "or switch the drone off and on once")
    if False in answers:
        return "the camera refused to switch to H.264"
    return "the camera didn't answer the switch"


def lower_bitrate(codec, target_kbps=MOBILE_KBPS, settle_s=6.0, sleep=None):
    """An H.264 camera sending more than target_kbps is asked for target_kbps (same picture
    size), and checked. Returns a short sentence for the log."""
    import time
    sleep = sleep or time.sleep
    spec = codec.query(MAIN_STREAM)
    if spec is None:
        return "the camera didn't answer the codec question"
    if spec["encoding"] != H264:
        return f"the camera sends {spec['codec']}: bitrate left as it is"
    if spec["kbps"] and spec["kbps"] <= target_kbps:
        return f"the camera sends {spec['kbps']} kbps already"
    w, h = (spec["width"], spec["height"]) if spec["width"] and spec["height"] else (1920, 1080)
    ok = codec.set_h264(w, h, target_kbps)
    log.info("[CODEC] main stream %d -> %d kbps (%dx%d): camera %s", spec["kbps"], target_kbps, w, h,
             {True: "said OK", False: "refused", None: "did not answer"}[ok])
    if not ok:
        return f"the camera {'refused' if ok is False else 'did not answer'}: still {spec['kbps']} kbps"
    waited, now = 0.0, None
    while waited < settle_s:
        sleep(1.0)
        waited += 1.0
        now = codec.query(MAIN_STREAM)
        if now and now["kbps"] and now["kbps"] <= target_kbps:
            return f"the camera now sends {now['kbps']} kbps (was {spec['kbps']})"
    return f"the camera said OK but still reports {now['kbps'] if now else spec['kbps']} kbps"
