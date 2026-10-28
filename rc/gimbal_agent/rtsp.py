"""Reading the camera's own video on the MK15: RTSP, H.264, without decoding it.

The SIYI camera serves its main stream over RTSP on the drone link (ZR10 / A8 mini:
rtsp://192.168.144.25:8554/main.264; ZT6 / ZT30 / ZR30: .../video1). We ask for RTP over the
RTSP TCP connection ("interleaved"), so nothing is lost between the camera and the MK15,
and turn the RTP packets back into whole H.264 frames (access units). The pixels are never
decoded: the MK15's CPU only moves bytes, and the picture stays exactly as sharp as the
camera made it.

A frame that lost a piece is dropped, and so is everything after it up to the next
keyframe: sending it would show as grey smears and blocks until the next keyframe anyway.

Standard library only (runs inside the Android app and in Termux).
"""

import base64
import collections
import logging
import socket
import struct
import time
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlsplit

log = logging.getLogger("rtsp")

USER_AGENT = "AgrocastRemote"
NO_VIDEO_S = 5.0                  # nothing from the camera for this long: the stream is gone
KEEPALIVE_MAX_S = 25.0            # RTSP sessions time out (usually 60 s) without a request
IDR, SEI, SPS, PPS, AUD, FILLER = 5, 6, 7, 8, 9, 12


class RtspError(Exception):
    pass


class UnsupportedCodec(RtspError):
    """The camera sends something other than H.264 (usually H.265) and H.265 wasn't allowed."""


# H.265 NAL unit types (RFC 7798 / ITU-T H.265)
H265_VPS, H265_SPS, H265_PPS, H265_AUD, H265_FILLER = 32, 33, 34, 35, 38
H265_AP, H265_FU = 48, 49


@dataclass
class Frame:
    ts_ms: int                    # camera clock, milliseconds, only ever counts up
    nals: List[bytes] = field(default_factory=list)
    key: bool = False             # contains an IDR (H.264) / IRAP (H.265) picture: a decoder can start here


def _connect(host, port, timeout):
    return socket.create_connection((host, port), timeout=timeout)


class RtspClient:
    def __init__(self, url, connect=_connect, timeout=5.0, clock=time.monotonic, allow_h265=False):
        """allow_h265: take an H.265 camera as it is (the server converts it), instead of
        refusing it with UnsupportedCodec."""
        self.url = url
        self.allow_h265 = allow_h265
        self.codec = "H264"
        self.vps = None
        u = urlsplit(url)
        if u.scheme != "rtsp" or not u.hostname:
            raise RtspError(f"not an rtsp:// address: {url}")
        self.host, self.port = u.hostname, u.port or 554
        self.connect, self.timeout, self.clock = connect, timeout, clock
        self.sock = None
        self._buf = bytearray()
        self.cseq = 0
        self.session = None
        self.keepalive_s = KEEPALIVE_MAX_S
        self.last_request = 0.0
        self.sps = self.pps = None
        self.channel = 0
        self._au = None           # frame being put together
        self._au_ts = None
        self._au_bad = False      # it lost a piece: never handed out
        self._ready = collections.deque()
        self._fu = None           # FU-A fragments of one NAL being put together
        self._last_seq = None
        self._broken = True       # wait for a keyframe before handing out frames
        self._ts_base = None
        self._ts_last = None
        self._ts_ext = 0
        self.frames_dropped = 0
        self._not_h264 = 0        # NAL types an H.264 camera never sends (an H.265 stream read as H.264)

    # ------------------------------------------------------------------ session
    def open(self):
        self.sock = self.connect(self.host, self.port, self.timeout)
        self.sock.settimeout(self.timeout)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        except OSError:
            pass
        self._request("OPTIONS", self.url)
        status, headers, body = self._request("DESCRIBE", self.url, {"Accept": "application/sdp"})
        base = headers.get("content-base") or headers.get("content-location") or self.url
        control = self._read_sdp(body.decode("utf-8", "replace"))
        track = _resolve_control(base, control)
        status, headers, _ = self._request("SETUP", track, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        sess = headers.get("session", "")
        self.session = sess.split(";")[0].strip()
        for part in sess.split(";")[1:]:
            k, _, v = part.strip().partition("=")
            if k.lower() == "timeout" and v.strip().isdigit():
                self.keepalive_s = max(5.0, min(KEEPALIVE_MAX_S, int(v) / 2))
        transport = headers.get("transport", "")
        for part in transport.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "interleaved" and v.split("-")[0].isdigit():
                self.channel = int(v.split("-")[0])
        self._request("PLAY", _play_url(base, self.url), {"Range": "npt=0.000-"})
        self.sock.settimeout(NO_VIDEO_S)
        return self

    def close(self):
        if self.sock is None:
            return
        try:
            if self.session:
                self.sock.settimeout(1.0)
                self._send("TEARDOWN", self.url, {})
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.sock = None

    def _send(self, method, url, extra):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}", f"User-Agent: {USER_AGENT}"]
        if self.session:
            lines.append(f"Session: {self.session}")
        lines += [f"{k}: {v}" for k, v in extra.items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.last_request = self.clock()

    def _request(self, method, url, extra=None):
        self._send(method, url, extra or {})
        while True:
            if self._peek() == b"$":
                self._read_interleaved()          # video can start before PLAY's answer
                continue
            status, headers, body = self._read_response()
            if headers.get("cseq", str(self.cseq)) != str(self.cseq):
                continue                          # the answer to an earlier keep-alive
            if status != 200:
                raise RtspError(f"camera answered {method} with {status}")
            return status, headers, body

    # ------------------------------------------------------------------ bytes in
    def _fill(self):
        try:
            chunk = self.sock.recv(65536)
        except socket.timeout:
            raise RtspError(f"no data from the camera for {self.sock.gettimeout():.0f} s")
        except OSError as e:
            raise RtspError(f"camera connection lost: {e}")
        if not chunk:
            raise RtspError("the camera closed the connection")
        self._buf += chunk

    def _peek(self):
        while not self._buf:
            self._fill()
        return bytes(self._buf[:1])

    def _take(self, n):
        while len(self._buf) < n:
            self._fill()
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_response(self):
        while b"\r\n\r\n" not in self._buf:
            if len(self._buf) > 65536:
                raise RtspError("camera sent a reply that is not RTSP")
            self._fill()
        end = self._buf.index(b"\r\n\r\n")
        head = bytes(self._buf[:end]).decode("utf-8", "replace").split("\r\n")
        del self._buf[:end + 4]
        parts = head[0].split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("RTSP/") or not parts[1].isdigit():
            raise RtspError(f"camera sent a reply that is not RTSP: {head[0][:60]!r}")
        headers = {}
        for line in head[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        body = self._take(int(headers.get("content-length", "0") or 0))
        return int(parts[1]), headers, body

    def _read_interleaved(self):
        _, channel, length = struct.unpack(">cBH", self._take(4))
        payload = self._take(length)
        return channel, payload

    # ------------------------------------------------------------------ SDP
    @property
    def params(self):
        """("H264", sps, pps) or ("H265", vps, sps, pps) once all are known, else None."""
        if self.codec == "H265":
            return ("H265", self.vps, self.sps, self.pps) if self.vps and self.sps and self.pps else None
        return ("H264", self.sps, self.pps) if self.sps and self.pps else None

    def _read_sdp(self, sdp):
        """The video track's control URL; parameter sets when the camera lists them."""
        control, in_video, codec = None, False, None
        for line in sdp.splitlines():
            line = line.strip()
            if line.startswith("m="):
                in_video = line.startswith("m=video")
            elif in_video and line.startswith("a=rtpmap:"):
                codec = line.split(" ", 1)[1].split("/")[0].upper() if " " in line else None
            elif in_video and line.startswith("a=fmtp:") and "sprop-parameter-sets=" in line:
                sets = line.split("sprop-parameter-sets=", 1)[1].split(";")[0].strip()
                for b64 in sets.split(","):
                    try:
                        nal = base64.b64decode(b64 + "=" * (-len(b64) % 4))
                    except ValueError:
                        continue
                    if nal and nal[0] & 0x1F == SPS:
                        self.sps = nal
                    elif nal and nal[0] & 0x1F == PPS:
                        self.pps = nal
            elif in_video and line.startswith("a=fmtp:"):
                for part in line.split(" ", 1)[-1].split(";"):            # H.265: sprop-vps/sps/pps
                    k, _, v = part.strip().partition("=")
                    if k in ("sprop-vps", "sprop-sps", "sprop-pps") and v:
                        try:
                            setattr(self, k[6:], base64.b64decode(v + "=" * (-len(v) % 4)))
                        except ValueError:
                            pass
            elif in_video and line.startswith("a=control:"):
                control = line[len("a=control:"):]
        if codec in ("H265", "HEVC") and self.allow_h265:
            self.codec = "H265"
        elif codec and codec != "H264":
            raise UnsupportedCodec(f"the camera sends {codec}; set it to H.264 in the SIYI app")
        if codec is None and "m=video" not in sdp:
            raise RtspError("the camera offers no video")
        return control

    # ------------------------------------------------------------------ frames
    def read_frame(self) -> Frame:
        """The next whole frame (blocks; raises RtspError when the camera stops)."""
        while not self._ready:
            if self.session and self.clock() - self.last_request >= self.keepalive_s:
                self._send("OPTIONS", self.url, {})         # keeps the session alive
            if self._peek() != b"$":
                self._read_response()                     # an answer to a keep-alive
                continue
            channel, payload = self._read_interleaved()
            if channel == self.channel:                   # (the other channel is RTCP)
                self._rtp(payload)
        return self._ready.popleft()

    def _rtp(self, pkt):
        if len(pkt) < 12 or pkt[0] >> 6 != 2:
            return
        cc, marker = pkt[0] & 0x0F, pkt[1] & 0x80
        seq, ts = struct.unpack(">HI", pkt[2:8])
        start = 12 + 4 * cc
        if pkt[0] & 0x10:                                 # header extension
            if len(pkt) < start + 4:
                return
            start += 4 + 4 * struct.unpack(">H", pkt[start + 2:start + 4])[0]
        end = len(pkt) - (pkt[-1] if pkt[0] & 0x20 else 0)
        payload = pkt[start:end]
        if self._last_seq is not None and seq != (self._last_seq + 1) & 0xFFFF:
            self._lost()
        self._last_seq = seq
        if self._au is not None and ts != self._au_ts:
            self._finish()                                # a frame whose last packet had no marker
        if self._au is None:
            self._au, self._au_ts = Frame(self._ms(ts)), ts
        if payload:
            self._depacketize(payload)
        if marker:
            self._finish()

    def _ms(self, ts):
        if self._ts_last is None:
            self._ts_base = ts
        else:
            d = (ts - self._ts_last) & 0xFFFFFFFF
            self._ts_ext += d - (1 << 32) if d >= 1 << 31 else d
        self._ts_last = ts
        return max(0, self._ts_ext // 90)

    def _lost(self):
        if not self._broken:
            log.info("[VIDEO] camera packets lost - skipping to the next keyframe")
        self._broken = True
        self._fu = None
        self._au_bad = self._au is not None

    def _depacketize(self, p):
        if self.codec == "H265":
            return self._depacketize_h265(p)
        kind = p[0] & 0x1F
        if kind <= 23:                                    # (0: not H.264, see _nal)
            self._nal(p)
        elif kind == 24:                                  # STAP-A: several small NALs
            i = 1
            while i + 2 <= len(p):
                n = struct.unpack(">H", p[i:i + 2])[0]
                if n == 0 or i + 2 + n > len(p):
                    break
                self._nal(p[i + 2:i + 2 + n])
                i += 2 + n
        elif kind == 28 and len(p) > 2:                   # FU-A: one NAL in pieces
            start, end = p[1] & 0x80, p[1] & 0x40
            if start:
                self._fu = bytearray([(p[0] & 0xE0) | (p[1] & 0x1F)]) + p[2:]
            elif self._fu is not None:
                self._fu += p[2:]
            if end and self._fu is not None:
                self._nal(bytes(self._fu))
                self._fu = None

    def _nal(self, nal):
        kind = nal[0] & 0x1F
        if kind in (0, 2, 3, 4):
            # H.265 NAL headers read as H.264 give these (VPS -> 0, SPS -> 2, PPS -> 4): the
            # camera changed its encoding in the middle of the stream (e.g. a view switch)
            self._not_h264 += 1
            if self._not_h264 >= 3:
                raise UnsupportedCodec("the camera switched to H.265")
            return
        if kind == SPS:
            self.sps = bytes(nal)
        elif kind == PPS:
            self.pps = bytes(nal)
        elif kind in (AUD, FILLER):
            return
        if kind == IDR:
            self._au.key = True
        self._au.nals.append(bytes(nal))

    def _depacketize_h265(self, p):
        if len(p) < 3:
            return
        kind = (p[0] >> 1) & 0x3F
        if kind < H265_AP:                                # one whole NAL
            self._nal_h265(p)
        elif kind == H265_AP:                             # several small NALs
            i = 2
            while i + 2 <= len(p):
                n = struct.unpack(">H", p[i:i + 2])[0]
                if n == 0 or i + 2 + n > len(p):
                    break
                self._nal_h265(p[i + 2:i + 2 + n])
                i += 2 + n
        elif kind == H265_FU:                             # one NAL in pieces
            fu = p[2]
            if fu & 0x80:
                self._fu = bytearray([(p[0] & 0x81) | ((fu & 0x3F) << 1), p[1]]) + p[3:]
            elif self._fu is not None:
                self._fu += p[3:]
            if fu & 0x40 and self._fu is not None:
                self._nal_h265(bytes(self._fu))
                self._fu = None

    def _nal_h265(self, nal):
        if len(nal) < 2:
            return
        kind = (nal[0] >> 1) & 0x3F
        if kind == H265_VPS:
            self.vps = bytes(nal)
        elif kind == H265_SPS:
            self.sps = bytes(nal)
        elif kind == H265_PPS:
            self.pps = bytes(nal)
        elif kind in (H265_AUD, H265_FILLER):
            return
        if 16 <= kind <= 21:                              # IRAP: a decoder can start here
            self._au.key = True
        self._au.nals.append(bytes(nal))

    def _finish(self):
        au, bad = self._au, self._au_bad
        self._au, self._fu, self._au_bad = None, None, False
        if au is None or not au.nals:
            return
        if au.key and self.params and not bad:
            self._broken = False
        if self._broken or bad:
            self.frames_dropped += 1
            return
        self._ready.append(au)


def _resolve_control(base, control):
    if not control or control == "*":
        return base
    if control.startswith("rtsp://"):
        return control
    return base.rstrip("/") + "/" + control.lstrip("/")


def _play_url(base, url):
    return base if base.startswith("rtsp://") else url


# ---------------------------------------------------------------------- SPS: picture size
class _Bits:
    def __init__(self, data):
        # emulation prevention bytes (00 00 03) are not part of the values
        self.d = data.replace(b"\x00\x00\x03", b"\x00\x00")
        self.i = 0

    def u(self, n):
        v = 0
        for _ in range(n):
            byte = self.d[self.i >> 3] if (self.i >> 3) < len(self.d) else 0
            v = (v << 1) | ((byte >> (7 - (self.i & 7))) & 1)
            self.i += 1
        return v

    def ue(self):
        zeros = 0
        while self.u(1) == 0 and zeros < 32:
            zeros += 1
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self):
        v = self.ue()
        return (v + 1) // 2 if v & 1 else -(v // 2)


def picture_size(sps) -> Optional[tuple]:
    """(width, height) from an H.264 SPS, or None if it can't be read. For the log only."""
    try:
        b = _Bits(sps[1:])
        profile = b.u(8)
        b.u(16)                                           # constraint flags, level
        b.ue()                                            # sps id
        chroma = 1
        if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
            chroma = b.ue()
            if chroma == 3:
                b.u(1)
            b.ue()
            b.ue()
            b.u(1)
            if b.u(1):                                    # scaling matrices
                for i in range(8 if chroma != 3 else 12):
                    if b.u(1):
                        last = nxt = 8
                        for _ in range(16 if i < 6 else 64):
                            if nxt:
                                nxt = (last + b.se()) % 256
                            last = nxt or last
        b.ue()                                            # log2_max_frame_num
        poc = b.ue()
        if poc == 0:
            b.ue()
        elif poc == 1:
            b.u(1)
            b.se()
            b.se()
            for _ in range(b.ue()):
                b.se()
        b.ue()
        b.u(1)
        w_mbs, h_map = b.ue() + 1, b.ue() + 1
        frame_mbs_only = b.u(1)
        if not frame_mbs_only:
            b.u(1)
        b.u(1)
        w, h = w_mbs * 16, h_map * 16 * (2 - frame_mbs_only)
        if b.u(1):                                        # cropping
            l, r, t, bt = b.ue(), b.ue(), b.ue(), b.ue()
            cx = 1 if chroma == 0 or chroma == 3 else 2
            cy = (1 if chroma in (0, 2, 3) else 2) * (2 - frame_mbs_only)
            w -= (l + r) * cx
            h -= (t + bt) * cy
        return (w, h) if 0 < w <= 8192 and 0 < h <= 8192 else None
    except Exception:
        return None


def picture_size_h265(sps) -> Optional[tuple]:
    """(width, height) from an H.265 SPS, or None if it can't be read. For the log only."""
    try:
        b = _Bits(sps[2:])
        b.u(4)                                            # vps id
        max_sub_layers = b.u(3)
        b.u(1)
        b.u(88)                                           # general profile, tier, flags
        b.u(8)                                            # general level
        present = [(b.u(1), b.u(1)) for _ in range(max_sub_layers)]
        if max_sub_layers > 0:
            for _ in range(max_sub_layers, 8):
                b.u(2)
        for profile, level in present:
            if profile:
                b.u(88)
            if level:
                b.u(8)
        b.ue()                                            # sps id
        chroma = b.ue()
        if chroma == 3:
            b.u(1)
        w, h = b.ue(), b.ue()
        if b.u(1):                                        # conformance window
            l, r, t, bt = b.ue(), b.ue(), b.ue(), b.ue()
            cx, cy = (2, 2) if chroma == 1 else ((2, 1) if chroma == 2 else (1, 1))
            w -= (l + r) * cx
            h -= (t + bt) * cy
        return (w, h) if 0 < w <= 8192 and 0 < h <= 8192 else None
    except Exception:
        return None


def size_of(params) -> Optional[tuple]:
    """Picture size from RtspClient.params, whichever the codec."""
    if not params:
        return None
    return picture_size_h265(params[2]) if params[0] == "H265" else picture_size(params[1])
