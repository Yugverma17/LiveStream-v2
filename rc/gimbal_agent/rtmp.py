"""Sending the camera's H.264 frames to the client's server over RTMP, as OBS does.

The server (mediamtx) is given exactly what the laptop's OBS gives it: connect to
rtmp://<ip>:1935/ and publish "<stream>?user=publisher&pass=<password>". The frames are
the camera's own, unchanged (no re-encoding), wrapped as FLV video messages.

Only what publishing needs: handshake, connect / createStream / publish, chunked messages
out, and enough reading to understand the server's answers. Standard library only.
"""

import logging
import os
import select
import socket
import struct
from urllib.parse import urlsplit

log = logging.getLogger("rtmp")

CHUNK_SIZE = 4096
CSID_CONTROL, CSID_COMMAND, CSID_DATA, CSID_VIDEO = 2, 3, 5, 6
SET_CHUNK_SIZE, ACK, USER_CONTROL, WINDOW_ACK, PEER_BW = 1, 3, 4, 5, 6
VIDEO, DATA_AMF0, COMMAND_AMF0 = 9, 18, 20


class RtmpError(Exception):
    pass


# ---------------------------------------------------------------------- AMF0
def amf_encode(*values):
    out = bytearray()
    for v in values:
        _amf_value(out, v)
    return bytes(out)


def _amf_value(out, v):
    if v is None:
        out += b"\x05"
    elif isinstance(v, bool):
        out += b"\x01" + (b"\x01" if v else b"\x00")
    elif isinstance(v, (int, float)):
        out += b"\x00" + struct.pack(">d", float(v))
    elif isinstance(v, str):
        b = v.encode()
        out += (b"\x02" + struct.pack(">H", len(b)) if len(b) < 0x10000 else b"\x0c" + struct.pack(">I", len(b))) + b
    elif isinstance(v, EcmaArray):
        out += b"\x08" + struct.pack(">I", len(v))
        _amf_pairs(out, v)
    elif isinstance(v, dict):
        out += b"\x03"
        _amf_pairs(out, v)
    else:
        raise TypeError(f"AMF0 can't encode {type(v).__name__}")


def _amf_pairs(out, d):
    for k, val in d.items():
        kb = k.encode()
        out += struct.pack(">H", len(kb)) + kb
        _amf_value(out, val)
    out += b"\x00\x00\x09"


class EcmaArray(dict):
    """onMetaData is sent as an ECMA array (an object with a count), as encoders do."""


def amf_decode(data):
    values, i = [], 0
    while i < len(data):
        v, i = _amf_read(data, i)
        values.append(v)
    return values


def _amf_read(d, i):
    t = d[i]
    i += 1
    if t == 0x00:
        return struct.unpack(">d", d[i:i + 8])[0], i + 8
    if t == 0x01:
        return bool(d[i]), i + 1
    if t == 0x02:
        n = struct.unpack(">H", d[i:i + 2])[0]
        return d[i + 2:i + 2 + n].decode("utf-8", "replace"), i + 2 + n
    if t == 0x0C:
        n = struct.unpack(">I", d[i:i + 4])[0]
        return d[i + 4:i + 4 + n].decode("utf-8", "replace"), i + 4 + n
    if t in (0x03, 0x08):
        if t == 0x08:
            i += 4
        obj = {}
        while i + 3 <= len(d) and d[i:i + 3] != b"\x00\x00\x09":
            n = struct.unpack(">H", d[i:i + 2])[0]
            key = d[i + 2:i + 2 + n].decode("utf-8", "replace")
            obj[key], i = _amf_read(d, i + 2 + n)
        return obj, i + 3
    if t == 0x0A:
        n = struct.unpack(">I", d[i:i + 4])[0]
        i += 4
        arr = []
        for _ in range(n):
            v, i = _amf_read(d, i)
            arr.append(v)
        return arr, i
    if t in (0x05, 0x06):
        return None, i
    if t == 0x0B:
        return struct.unpack(">d", d[i:i + 8])[0], i + 10
    raise RtmpError(f"unknown AMF0 type 0x{t:02x}")


# ---------------------------------------------------------------------- FLV video (H.264)
def avc_sequence_header(sps, pps):
    """AVCDecoderConfigurationRecord: what a player needs before the first frame."""
    record = (bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]) + struct.pack(">H", len(sps)) + sps
              + b"\x01" + struct.pack(">H", len(pps)) + pps)
    return b"\x17\x00\x00\x00\x00" + record


def avc_frame(nals, key, cts=0):
    """cts: display time minus decode time (ms), only non-zero with B-frames."""
    body = b"".join(struct.pack(">I", len(n)) + n for n in nals)
    return bytes([0x17 if key else 0x27, 1]) + (int(cts) & 0xFFFFFF).to_bytes(3, "big") + body


# ---------------------------------------------------------------------- FLV video (H.265, "enhanced RTMP")
# A camera that can only send H.265 (bard's ZR10) is sent as it is, in the enhanced-RTMP
# format mediamtx reads (FourCC "hvc1"); the server converts it to H.264 (edge/transcode.py).
HVC1 = b"hvc1"
FOURCC_HEVC = float(int.from_bytes(HVC1, "big"))       # onMetaData videocodecid for H.265


def _rbsp(nal):
    return nal.replace(b"\x00\x00\x03", b"\x00\x00")


def hevc_config_record(vps, sps, pps):
    """HEVCDecoderConfigurationRecord (ISO 14496-15) from the camera's VPS, SPS and PPS."""
    r = _rbsp(sps)
    ptl = r[3:15] if len(r) >= 15 else bytes([1]) + bytes(11)      # profile/tier/level, as in the SPS
    max_sub_layers = ((r[2] >> 1) & 0x07) if len(r) > 2 else 0
    out = bytearray([1]) + ptl
    out += bytes([0xF0, 0x00, 0xFC, 0xFD, 0xF8, 0xF8, 0x00, 0x00])  # 4:2:0, 8 bit, frame rate unknown
    out += bytes([((max_sub_layers + 1) << 3) | (1 << 2) | 3])         # 4-byte NAL lengths
    out += bytes([3])
    for kind, nal in ((32, vps), (33, sps), (34, pps)):
        out += bytes([0x80 | kind]) + struct.pack(">HH", 1, len(nal)) + nal
    return bytes(out)


def hevc_sequence_start(vps, sps, pps):
    return bytes([0x80 | (1 << 4) | 0]) + HVC1 + hevc_config_record(vps, sps, pps)


def hevc_frame(nals, key, cts=0):
    body = b"".join(struct.pack(">I", len(n)) + n for n in nals)
    return (bytes([0x80 | ((1 if key else 2) << 4) | 1]) + HVC1
            + (int(cts) & 0xFFFFFF).to_bytes(3, "big") + body)


# ---------------------------------------------------------------------- chunk stream
def chunk_message(csid, msg_type, ts, stream_id, payload, chunk_size=CHUNK_SIZE):
    """One message as RTMP chunks: a full (type 0) header, then type 3 continuations."""
    ts = int(ts) & 0xFFFFFFFF
    ext = ts >= 0xFFFFFF
    head = (bytes([csid & 0x3F]) + struct.pack(">I", 0xFFFFFF if ext else ts)[1:]
            + struct.pack(">I", len(payload))[1:] + bytes([msg_type]) + struct.pack("<I", stream_id))
    ext_b = struct.pack(">I", ts) if ext else b""
    out = bytearray(head + ext_b + payload[:chunk_size])
    for i in range(chunk_size, len(payload), chunk_size):
        out += bytes([0xC0 | (csid & 0x3F)]) + ext_b + payload[i:i + chunk_size]
    return bytes(out)


class ChunkReader:
    """Turns the bytes the server sends into whole messages: (type, stream id, payload)."""

    def __init__(self):
        self.buf = bytearray()
        self.chunk_size = 128
        self.streams = {}            # csid -> [ts, length, type, stream id, ext, partial payload]

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            msg = self._one()
            if msg is None:
                return out
            if msg[0] == SET_CHUNK_SIZE and len(msg[2]) >= 4:
                self.chunk_size = struct.unpack(">I", msg[2][:4])[0] & 0x7FFFFFFF
            out.append(msg)

    def _one(self):
        b = self.buf
        if not b:
            return None
        fmt, csid, i = b[0] >> 6, b[0] & 0x3F, 1
        if csid == 0:
            if len(b) < 2:
                return None
            csid, i = 64 + b[1], 2
        elif csid == 1:
            if len(b) < 3:
                return None
            csid, i = 64 + b[1] + 256 * b[2], 3
        st = self.streams.setdefault(csid, [0, 0, 0, 0, False, bytearray()])
        need = (11, 7, 3, 0)[fmt]
        if len(b) < i + need:
            return None
        if fmt <= 2:
            ts = int.from_bytes(b[i:i + 3], "big")
        if fmt <= 1:
            st[1] = int.from_bytes(b[i + 3:i + 6], "big")
            st[2] = b[i + 6]
        if fmt == 0:
            st[3] = struct.unpack("<I", b[i + 7:i + 11])[0]
        i += need
        ext = st[4] if fmt == 3 else ts == 0xFFFFFF
        if ext:
            if len(b) < i + 4:
                return None
            ts = struct.unpack(">I", b[i:i + 4])[0]
            i += 4
        part = st[5]
        take = min(self.chunk_size, st[1] - len(part))
        if len(b) < i + take:
            return None
        if fmt <= 2:
            st[0] = ts if fmt == 0 else st[0] + ts
            st[4] = ext
        part += b[i:i + take]
        del b[:i + take]
        if len(part) < st[1]:
            return self._one() if b else None
        st[5] = bytearray()
        return st[2], st[3], bytes(part)


# ---------------------------------------------------------------------- publisher
def _connect(host, port, timeout):
    return socket.create_connection((host, port), timeout=timeout)


class RtmpPublisher:
    def __init__(self, server, stream_key, connect=_connect, timeout=10.0):
        u = urlsplit(server)
        if u.scheme != "rtmp" or not u.hostname:
            raise RtmpError(f"not an rtmp:// address: {server}")
        self.server, self.stream_key = server, stream_key
        self.host, self.port = u.hostname, u.port or 1935
        self.app = u.path.strip("/")
        self.connect, self.timeout = connect, timeout
        self.sock = None
        self.reader = ChunkReader()
        self.inbox = []
        self.stream_id = 0
        self.txn = 0
        self.bytes_sent = 0

    @property
    def where(self):
        """For the log: the server, never the password."""
        return f"{self.host}:{self.port}/{self.stream_key.split('?')[0]}"

    def open(self):
        self.sock = self.connect(self.host, self.port, self.timeout)
        self.sock.settimeout(self.timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 * 1024)
        except OSError:
            pass
        self._handshake()
        self._send(CSID_CONTROL, SET_CHUNK_SIZE, 0, 0, struct.pack(">I", CHUNK_SIZE))
        self._command(0, "connect", {"app": self.app, "type": "nonprivate", "flashVer": "FMLE/3.0 (compatible; AgrocastRemote)",
                                     "tcUrl": self.server.rstrip("/") + "/" if not self.app else self.server})
        self._wait_result(self.txn, "connect")
        self._command(0, "releaseStream", None, self.stream_key)
        self._command(0, "FCPublish", None, self.stream_key)
        self._command(0, "createStream", None)
        res = self._wait_result(self.txn, "createStream")
        self.stream_id = int(res[3]) if len(res) > 3 and isinstance(res[3], float) else 1
        self._command(self.stream_id, "publish", None, self.stream_key, "live")
        self._wait_status("NetStream.Publish.Start")
        return self

    def _handshake(self):
        c1 = struct.pack(">II", 0, 0) + os.urandom(1528)
        self.sock.sendall(b"\x03" + c1)
        s0s1 = self._recv_exact(1 + 1536)
        if s0s1[0] != 3:
            raise RtmpError("the server does not speak RTMP")
        self._recv_exact(1536)                                  # S2 (our C1 echoed)
        self.sock.sendall(s0s1[1:])                             # C2 = S1

    def _recv_exact(self, n):
        out = bytearray()
        while len(out) < n:
            try:
                chunk = self.sock.recv(n - len(out))
            except socket.timeout:
                raise RtmpError("the server stopped answering")
            except OSError as e:
                raise RtmpError(f"connection to the server lost: {e}")
            if not chunk:
                raise RtmpError("the server closed the connection")
            out += chunk
        return bytes(out)

    def _send(self, csid, msg_type, ts, stream_id, payload):
        data = chunk_message(csid, msg_type, ts, stream_id, payload)
        try:
            self.sock.sendall(data)
        except socket.timeout:
            raise RtmpError("upload stalled: the internet connection is too slow or gone")
        except OSError as e:
            raise RtmpError(f"connection to the server lost: {e}")
        self.bytes_sent += len(data)

    def _command(self, stream_id, name, *args):
        self.txn += 1
        self._send(CSID_COMMAND, COMMAND_AMF0, 0, stream_id, amf_encode(name, float(self.txn), *args))

    def _messages(self):
        """Server messages, reading more when there are none waiting."""
        while True:
            while self.inbox:
                yield self.inbox.pop(0)
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                raise RtmpError("the server stopped answering")
            except OSError as e:
                raise RtmpError(f"connection to the server lost: {e}")
            if not data:
                raise RtmpError("the server closed the connection (wrong password or stream name?)")
            self.inbox += self.reader.feed(data)

    def _handle_control(self, msg_type, payload):
        if msg_type == USER_CONTROL and len(payload) >= 6 and struct.unpack(">H", payload[:2])[0] == 6:
            self._send(CSID_CONTROL, USER_CONTROL, 0, 0, b"\x00\x07" + payload[2:6])   # ping -> pong

    def _wait_result(self, txn, what):
        for msg_type, _, payload in self._messages():
            if msg_type != COMMAND_AMF0:
                self._handle_control(msg_type, payload)
                continue
            vals = amf_decode(payload)
            if len(vals) > 1 and vals[1] == float(txn):
                if vals[0] == "_result":
                    return vals
                info = vals[3] if len(vals) > 3 and isinstance(vals[3], dict) else {}
                raise RtmpError(f"the server refused {what}: {info.get('description') or info.get('code') or vals[0]}")

    def _wait_status(self, code):
        for msg_type, _, payload in self._messages():
            if msg_type != COMMAND_AMF0:
                self._handle_control(msg_type, payload)
                continue
            vals = amf_decode(payload)
            if vals and vals[0] == "onStatus":
                info = vals[3] if len(vals) > 3 and isinstance(vals[3], dict) else {}
                if info.get("code") == code:
                    return info
                if info.get("level") == "error":
                    raise RtmpError(f"the server refused the video: {info.get('description') or info.get('code')}")
            elif vals and vals[0] == "_error":
                raise RtmpError("the server refused the video (wrong password or stream name?)")

    # ------------------------------------------------------------------ video out
    def send_metadata(self, width=None, height=None, codec="H264"):
        meta = EcmaArray(videocodecid=FOURCC_HEVC if codec == "H265" else 7.0, duration=0.0)  # video only
        if width and height:
            meta.update(width=float(width), height=float(height))
        self._send(CSID_DATA, DATA_AMF0, 0, self.stream_id, amf_encode("@setDataFrame", "onMetaData", meta))

    def send_sequence_header(self, params, ts_ms):
        """params: ("H264", sps, pps) or ("H265", vps, sps, pps)."""
        body = hevc_sequence_start(*params[1:]) if params[0] == "H265" else avc_sequence_header(*params[1:])
        self._send(CSID_VIDEO, VIDEO, ts_ms, self.stream_id, body)

    def send_frame(self, nals, key, ts_ms, cts=0, codec="H264"):
        """ts_ms: decode time; cts: display time minus decode time."""
        body = hevc_frame(nals, key, cts) if codec == "H265" else avc_frame(nals, key, cts)
        self._send(CSID_VIDEO, VIDEO, ts_ms, self.stream_id, body)

    def poll(self):
        """Read whatever the server sent (answer pings, notice a closed connection)
        without waiting. Call now and then while sending."""
        try:
            ready = select.select([self.sock], [], [], 0)[0]
        except (OSError, ValueError) as e:
            raise RtmpError(f"connection to the server lost: {e}")
        if not ready:
            return
        try:
            data = self.sock.recv(65536)
        except OSError as e:
            raise RtmpError(f"connection to the server lost: {e}")
        if not data:
            raise RtmpError("the server closed the connection")
        for msg_type, _, payload in self.reader.feed(data):
            if msg_type == COMMAND_AMF0:
                vals = amf_decode(payload)
                info = vals[3] if len(vals) > 3 and isinstance(vals[3], dict) else {}
                if info.get("level") == "error":
                    raise RtmpError(f"the server stopped the video: {info.get('description') or info.get('code')}")
            else:
                self._handle_control(msg_type, payload)

    def close(self):
        if self.sock is None:
            return
        try:
            self.sock.settimeout(1.0)
            self._command(0, "FCUnpublish", None, self.stream_key)
            self._command(0, "deleteStream", None, float(self.stream_id))
        except Exception:                               # closing anyway
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.sock = None
